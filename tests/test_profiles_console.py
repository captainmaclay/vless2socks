"""Пульт профилей (profiles_console.py, SYSTEM_PROFILE_SPEC.md 20): data, actions, how it is started,
and the window itself built off screen (withdrawn, no tray, no IPC port)."""

import json
import unittest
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
        self.assertTrue(pc.console_command()[-1].endswith("profiles_console.py"))
        with mock.patch.object(pc.sys, "frozen", True, create=True):
            self.assertEqual(pc.console_command()[-1], "--profiles-console")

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

    def test_sizes_are_vertical_and_distinct(self):
        widths = [s["width"] for s in pc.SIZES.values()]
        self.assertEqual(widths, sorted(set(widths)))
        self.assertIn(pc.DEFAULT_SIZE, pc.SIZES)


class WindowTest(unittest.TestCase):
    """The real window, withdrawn: cards per size, buttons enabled only for installed components."""

    def setUp(self):
        patches = [mock.patch.object(pc.ProfilesConsole, "_start_server"),
                   mock.patch.object(pc.ProfilesConsole, "_start_tray"),
                   mock.patch.object(pc.ProfilesConsole, "refresh"),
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

    def test_cross_hides_to_tray(self):
        self.app._tray = mock.Mock()
        self.app.root.deiconify()
        self.app.hide_to_tray()
        self.assertEqual(self.app.root.state(), "withdrawn")


if __name__ == "__main__":
    unittest.main()
