"""Пульт профилей (profiles_console.py, SYSTEM_PROFILE_SPEC.md 20): data, actions, how it is started,
and the window itself built off screen (withdrawn, no tray, no IPC port)."""

import json
import socket
import threading
import time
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


class FakeHost:
    """The host's IPC for the window: never the live 10199."""

    def __init__(self, nodes=None):
        self.nodes = nodes
        self.calls = []

    def node_list(self):
        self.calls.append("NODE_LIST")
        return self.nodes

    def refresh(self):
        self.calls.append("REFRESH")
        return "OK"

    def node_check_ip(self, port, bridge=False):
        self.calls.append(("NODE_CHECK_IP", port, bridge))
        return {"ok": True}

    def services_restart(self, which):
        self.calls.append(("SERVICES_RESTART", which))
        return {"ok": True, "started": True}


NODE = {"sid": "Proxy-3", "port": 1015, "listen": "127.0.0.1:1015", "name": "SystemProxy1", "running": True,
        "healthy": True, "ip": "2.26.149.90", "country": "Finland", "system_proxy": True}


class DataTest(unittest.TestCase):
    def test_rows_from_running_gui_carry_node_state(self):
        d = _profiles()
        rows, live, err = pc.fetch_rows(nodes=lambda: [NODE], load=lambda: d)
        self.assertTrue(live)
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id[1]["ip"], "2.26.149.90")
        self.assertEqual(by_id[1]["dot"], pc.C["green"])
        self.assertTrue(by_id[1]["installed"]["chrome"])            # pinned -> Chrome possible
        self.assertFalse(by_id[5]["installed"]["chrome"])           # not pinned -> no Chrome
        self.assertEqual(by_id[5]["dot"], pc.C["red"])

    def test_without_gui_reads_the_file_and_says_so(self):
        d = _profiles()
        rows, live, err = pc.fetch_rows(nodes=lambda: None, load=lambda: d)
        self.assertFalse(live)
        self.assertEqual([r["logical"] for r in rows], [1, 2])     # ordered by logical number
        self.assertEqual(rows[1]["dot"], pc.C["muted"])             # pinned but state unknown

    def test_unreadable_file_gives_the_reason(self):
        def boom():
            raise sp.SystemProfileError("bad_json")
        rows, live, err = pc.fetch_rows(nodes=lambda: None, load=boom)
        self.assertEqual(rows, [])
        self.assertTrue(err)

    def test_check_ip_goes_to_the_pinned_node(self):
        d, host = _profiles(), FakeHost()
        self.assertEqual(pc.check_ip(1, True, host=host, load=lambda: d), "")
        self.assertEqual(host.calls, [("NODE_CHECK_IP", 1015, True)])
        self.assertEqual(pc.check_ip(5, host=host, load=lambda: d), "no pinned node")

    def test_wsl_restart_by_the_host_else_here(self):
        local = mock.Mock(return_value=(True, "here"))
        host = FakeHost()
        ok, msg = pc.restart_wsl_any(host, local)
        self.assertTrue(ok)
        self.assertEqual(host.calls, [("SERVICES_RESTART", "wsl")])
        local.assert_not_called()
        host.services_restart = lambda which: None                  # host not running
        self.assertEqual(pc.restart_wsl_any(host, local), (True, "here"))
        host.services_restart = lambda which: {"ok": False, "error": "restart in progress"}
        ok, msg = pc.restart_wsl_any(host, local)
        self.assertFalse(ok)
        self.assertIn("restart in progress", msg)


class MainTest(unittest.TestCase):
    """main(): a second start shows the window; a second --background start does nothing."""

    def _main(self, argv, running):
        sent = []

        def send(cmd, timeout=1.0):
            sent.append(cmd)
            return "OK" if running else None
        app = mock.Mock()
        with mock.patch.object(pc, "send_console", side_effect=send), \
             mock.patch.object(pc, "ProfilesConsole", return_value=app) as cls, \
             mock.patch("vless2socks.session_env.scrub_session_env"):
            self.assertEqual(pc.main(argv), 0)
        return sent, cls, app

    def test_second_start_shows_the_running_one(self):
        sent, cls, _ = self._main([], True)
        self.assertEqual(sent, ["SHOW"])
        cls.assert_not_called()

    def test_second_background_start_does_nothing(self):
        sent, cls, _ = self._main(["--background"], True)
        self.assertEqual(sent, ["PING"])                            # no SHOW: no window pops up
        cls.assert_not_called()

    def test_first_starts(self):
        _, cls, app = self._main([], False)
        cls.assert_called_once_with(background=False)
        app.root.mainloop.assert_called_once()
        _, cls, _ = self._main(["--background"], False)
        cls.assert_called_once_with(background=True)

    def test_port_taken_while_starting(self):
        sent = []
        with mock.patch.object(pc, "send_console", side_effect=lambda c, timeout=1.0: sent.append(c)), \
             mock.patch.object(pc, "ProfilesConsole", side_effect=OSError("taken")), \
             mock.patch("vless2socks.session_env.scrub_session_env"):
            self.assertEqual(pc.main(["--background"]), 0)
        self.assertEqual(sent, ["PING"])


class ManifestTest(unittest.TestCase):
    def test_stage_4_manifest(self):
        import mod_host
        import store
        m = mod_host.load_manifest(pc.MOD_DIR)
        self.assertEqual(m.api, 2)
        self.assertTrue(m.service)
        self.assertEqual(m.control_port, pc.CONSOLE_PORT)
        self.assertEqual(set(m.backup_files), {"system_profiles.json", "logs/profile_tails.log"})
        self.assertEqual(set(m.ipc_commands), set(store.IPC_COMMANDS))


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
        with mock.patch.object(pc.system_profiles, "port_of_profile", return_value=1017) as port, \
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
                   mock.patch.object(pc.ProfilesConsole, "_start_workers"),   # no NODE_LIST to the live host
                   mock.patch.object(pc.CardsPusher, "start"),          # no MOD_CARDS / tags to the live host
                   mock.patch.object(pc, "icon_path", return_value=None),
                   mock.patch.object(pc, "_set_app_id")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.host = FakeHost()
        self.app = pc.ProfilesConsole(background=True, host=self.host)     # withdrawn from the first moment
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))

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
        self.app.hide_to_tray()
        self.assertEqual(self.app.root.state(), "withdrawn")

    def test_background_start_shows_no_window(self):
        self.assertTrue(self.app.background)
        self.assertEqual(self.app.root.state(), "withdrawn")

    def test_rename_and_order_go_through_the_mods_store(self):
        store = mock.Mock()
        self.app.store = store
        self.app.rows = [{**self._row(), "user_name": "", "sid": "Profile-1"}]
        self.assertEqual(self.app.rename(1, "Work"), "")
        store.set_name.assert_called_once_with(1, "Work")
        self.assertEqual(self.app.rows[0]["name"], "Work")
        with mock.patch.object(pc.threading, "Thread"):
            self.assertEqual(self.app.drop_order([1]), "")
        store.set_positions.assert_called_once_with([1])

    def _agy_buttons(self):
        out = []

        def walk(w):
            for c in w.winfo_children():
                if getattr(c, "agy", False):
                    out.append(c)
                walk(c)
        walk(self.app.list)
        return out

    def test_no_check_ip_buttons_and_agy_only_where_added(self):
        """11.11.2026: Check IP / Check IP + 🌉 are gone from the cards; "agy" is on the cards it was added to."""
        rows = [{**self._row(), "on_bridge": True, "running": True, "agy": True},
                {**self._row(), "id": 2, "logical": 2, "name": "Profile-2", "agy": False},
                {**self._row(), "id": 3, "logical": 3, "name": "Profile-3", "port": None, "agy": True}]
        for key in pc.SIZES:
            with self.subTest(size=key):
                self.app.size = key
                self.app._apply(rows, True, "")
                self.app._sig = None
                self.app.render()
                texts_ = [t for t, _fg in self._labels()]
                for gone in ("Check IP", "Check IP + 🌉", "IP", "IP+🌉"):
                    self.assertNotIn(gone, texts_)
                agy = self._agy_buttons()
                self.assertEqual(len(agy), 2)                       # Profile-1 and Profile-3, not Profile-2
                fgs = sorted(b.cget("fg") for b in agy)
                self.assertEqual(fgs, sorted([pc.C["yellow"], pc.C["muted"]]))    # not pinned: muted

    def test_agy_button_opens_the_launcher_console(self):
        with mock.patch.object(pc, "open_agy") as op:
            self.app.run({**self._row(), "agy": True}, "agy")
        op.assert_called_once_with(1)

    def test_open_agy_starts_agy_launch_in_a_new_console(self):
        popen = mock.Mock()
        pc.open_agy(4, popen=popen)
        cmd = popen.call_args[0][0]
        self.assertTrue(cmd[0].lower().endswith("python.exe"))
        self.assertEqual(cmd[1:], [str(pc.MOD_DIR / "agy_launch.py"), "--profile", "4"])
        self.assertEqual(popen.call_args[1]["creationflags"], getattr(pc.subprocess, "CREATE_NEW_CONSOLE", 0))

    def test_card_menu_adds_and_removes_agy(self):
        store = mock.Mock()
        self.app.store = store
        self.app.rows = [{**self._row(), "agy": False}]
        menu = self.app.show_card_menu(1, 0, 0, popup=False)
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) == "command"]
        self.assertIn("➕ Добавить agy", labels)
        self.assertEqual(self.app.toggle_agy(1), "")
        store.set_agy.assert_called_once_with(1, True)
        self.assertTrue(self.app.rows[0]["agy"])
        menu = self.app.show_card_menu(1, 0, 0, popup=False)
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) == "command"]
        self.assertIn("➖ Убрать agy", labels)
        self.app.toggle_agy(1)
        store.set_agy.assert_called_with(1, False)
        self.assertFalse(self.app.rows[0]["agy"])

    def test_row_carries_the_agy_flag(self):
        self.assertTrue(pc.row_of({"id": 1, "logical": 1, "agy": True}, False)["agy"])
        self.assertFalse(pc.row_of({"id": 2, "logical": 2}, False)["agy"])

    def test_settings_menu_toggles_desktop_shortcuts_and_opens_tails(self):
        with mock.patch.object(pc.settings_manager, "get_setting", return_value=True), \
             mock.patch.object(pc.settings_manager, "set_setting") as save:
            menu = self.app.show_settings_menu(popup=False)
            self.assertTrue(self.app.desktop_var.get())
            self.app.desktop_var.set(False)
            menu.invoke(0)                                          # the checkbutton flips it back on
            save.assert_called_once_with(sp.DESKTOP_SHORTCUTS_KEY, True)
        with mock.patch.object(self.app.dialogs, "open_tails") as tails:
            self.app.show_settings_menu(popup=False)
            self.app._settings_menu.invoke(2)
        tails.assert_called_once()
        self.assertEqual(self.app._settings_menu.entrycget(2, "label"), pc.texts.t("settings_tails"))

    def test_gear_is_on_the_title_line(self):
        self.assertIs(self.app.btn_gear.master, self.app.head_lines[0])

    def test_quit_stops_both_pushers(self):
        self.app.pusher.stop = mock.Mock()
        self.app.tags_pusher.stop = mock.Mock()
        with mock.patch.object(self.app.root, "after"):
            self.app.quit()
        self.app.pusher.stop.assert_called_once()
        self.app.tags_pusher.stop.assert_called_once()

    def test_queued_work_runs_on_the_tk_thread_one_event_each(self):
        ran = []
        self.app._ui(lambda: 1 / 0)                                 # a broken job does not stop the next
        self.app._ui(lambda: ran.append("a"))
        self.app._take_jobs()
        self.app.root.update()
        self.assertEqual(ran, ["a"])


class BackgroundServiceTest(unittest.TestCase):
    """The whole mod in --background: real control server (a free port, never 10198), Tk mainloop, workers and
    pushers; only the host is fake. An ACTION sent before mainloop runs (the ensure_running start) is not lost."""

    def test_service_round_trip(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        pushed = []
        d = _profiles()
        sp.save(d)
        self.addCleanup(lambda: sp.STORE_FILE.unlink(missing_ok=True))
        host = FakeHost([NODE])
        with mock.patch.object(pc, "CONSOLE_PORT", port), mock.patch.object(pc, "_set_app_id"), \
             mock.patch.object(pc, "_set_dpi_aware"), mock.patch.object(pc, "icon_path", return_value=None), \
             mock.patch.object(pc.ProfilesConsole, "_start_tray"), \
             mock.patch.object(pc, "_push", side_effect=lambda line: pushed.append(line) or True):
            app = pc.ProfilesConsole(background=True, host=host)
            self.assertEqual(app.root.state(), "withdrawn")
            result = {}

            def ask(line):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
                    c.settimeout(5)
                    c.sendall(f"{line}\n".encode("utf-8"))
                    buf = b""
                    while not buf.endswith(b"\n"):
                        chunk = c.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                return buf.decode("utf-8").strip()

            def client():
                try:
                    result["action"] = ask('ACTION {"card": null, "id": "create", "args": []}')
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline and not (
                            len(sp.load()["profiles"]) == 3 and any(x.startswith("MOD_NODE_TAGS") for x in pushed)
                            and any(x.startswith("MOD_CARDS") and "Profile-" in x for x in pushed)):
                        time.sleep(0.05)
                    result["ping"] = ask("PING")
                    result["ipc"] = json.loads(ask("IPC GET_SYSTEM_PROFILES"))
                    result["event"] = ask("EVENT backup_restored {}")
                finally:
                    result["quit"] = ask("QUIT")

            threading.Thread(target=client, daemon=True).start()     # starts before mainloop
            guard = app.root.after(15000, app.root.destroy)
            app.root.mainloop()
            del guard
        self.assertEqual(result.get("action"), "OK")
        self.assertEqual(result.get("ping"), "OK")
        self.assertEqual(result.get("event"), "OK")
        self.assertEqual(result.get("quit"), "OK")
        self.assertEqual(len(sp.load()["profiles"]), 3)              # the early ACTION was carried out
        by = {p["id"]: p for p in result["ipc"]["profiles"]}
        self.assertEqual(by[1]["node"]["sid"], "Proxy-3")
        tags = [json.loads(x.split(" ", 2)[2]) for x in pushed if x.startswith("MOD_NODE_TAGS")]
        self.assertTrue(all(t["complete"] for t in tags))
        self.assertIn("1015", tags[-1]["nodes"])
        with self.assertRaises(OSError):                             # the port is released
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()


if __name__ == "__main__":
    unittest.main()
