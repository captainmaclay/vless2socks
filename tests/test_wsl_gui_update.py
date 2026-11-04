"""«Обновить GUI_WSL версию» (wsl_gui_update.py): which profiles, the apt run per distro through the pinned
SOCKS port, the fallback port, the restart of the chosen open GUIs only; and the buttons in the GUI / Пульт."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import system_profiles as sp
import wsl_gui_update as wgu


def _done(code=0, out=""):
    return subprocess.CompletedProcess([], code, out.encode(), b"")


class FakeWsl:
    """wsl.exe: ps -> the open GUI ids; the apt script -> marks; records every script and its port."""

    def __init__(self, running="", before="4.29.0", after="4.30.0", fail_ports=()):
        self.running, self.before, self.after, self.fail_ports = running, before, after, set(fail_ports)
        self.scripts = []

    def __call__(self, cmd, **kw):
        script = cmd[-1]
        self.scripts.append(script)
        if script.startswith("ps -eo"):
            return _done(0, self.running)
        if "apt-get" in script:
            port = int(script.split("socks5h://127.0.0.1:")[1].split()[0])
            if port in self.fail_ports:
                return _done(10, f"V2S_BEFORE={self.before}\nE: failed\nV2S_ERROR=apt update через :{port} не прошёл\n")
            return _done(0, f"V2S_BEFORE={self.before}\nGet:1 https://downloads.claude.ai stable InRelease\n"
                            f"V2S_CANDIDATE={self.after}\nV2S_AFTER={self.after}\n")
        return _done(0, "")

    def apt_ports(self):
        return [int(s.split("socks5h://127.0.0.1:")[1].split()[0]) for s in self.scripts if "apt-get" in s]

    def stopped(self):
        return [s for s in self.scripts if "pkill -TERM" in s]


class WslGuiUpdate(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vless_wgu_"))
        self.patches = [mock.patch.object(sp, "GUI_VBS_DIR", self.tmp / "herdrCenter"),
                        mock.patch.object(sp, "CLI_BAT_DIR", self.tmp / "Proxy"),
                        mock.patch.object(sp, "SHORTCUT_DIRS", (self.tmp / "ink",)),
                        mock.patch.object(wgu.time, "sleep")]
        for p in self.patches:
            p.start()
        sp.GUI_VBS_DIR.mkdir()
        (self.tmp / "ink").mkdir()
        self.data = sp.empty()
        for pid in (1, 2, 3):
            sp.create(self.data, pid=pid, logical=pid)
        for pid, port in ((1, 1015), (2, 1016)):
            for p in self.data["profiles"]:
                if p["id"] == pid:
                    p["pinned_port"] = port
            (sp.GUI_VBS_DIR / f"run_claude_gui_{pid}.vbs").write_text('Const DISTRO = "Ubuntu-24.04"\n')
            (self.tmp / "ink" / sp.shortcut_name("gui", pid)).write_text("lnk")

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_targets_keep_only_profiles_with_a_wsl_gui(self):
        chosen, skipped = wgu.targets([1, 2, 3], self.data)
        self.assertEqual([(t.pid, t.port, t.distro) for t in chosen], [(1, 1015, "Ubuntu-24.04"), (2, 1016, "Ubuntu-24.04")])
        self.assertEqual(len(skipped), 1)
        text, ok = wgu.confirm_text([3], self.data)
        self.assertFalse(ok)

    def test_one_apt_run_per_distro_through_the_pinned_port_and_restart_of_the_chosen_open_gui(self):
        wsl = FakeWsl(running="1\n3\n")
        started = []
        res = wgu.update([1, 2], log=lambda s: None, run=wsl, startfile=started.append, data=self.data)
        self.assertTrue(res.ok)
        self.assertEqual(wsl.apt_ports(), [1015])                  # once for the shared distro
        self.assertEqual(res.versions, {"Ubuntu-24.04": ("4.29.0", "4.30.0")})
        self.assertEqual(len(wsl.stopped()), 1)                    # only profile 1 was open
        self.assertIn("claude-gui-1", wsl.stopped()[0])
        self.assertEqual(len(started), 1)
        self.assertTrue(started[0].endswith(sp.shortcut_name("gui", 1)))
        self.assertEqual(len(res.still_old), 1)                    # profile 3 open, not chosen

    def test_next_pinned_port_when_one_does_not_answer(self):
        wsl = FakeWsl(fail_ports={1015})
        res = wgu.update([1, 2], log=lambda s: None, run=wsl, startfile=lambda p: None, data=self.data)
        self.assertTrue(res.ok)
        self.assertEqual(wsl.apt_ports(), [1015, 1016])

    def test_same_version_restarts_nothing(self):
        wsl = FakeWsl(running="1\n", before="4.30.0", after="4.30.0")
        started = []
        res = wgu.update([1], log=lambda s: None, run=wsl, startfile=started.append, data=self.data)
        self.assertTrue(res.ok)
        self.assertEqual(started, [])
        self.assertEqual(wsl.stopped(), [])
        self.assertIn("уже последняя", res.lines[0])

    def test_failure_is_reported(self):
        wsl = FakeWsl(fail_ports={1015, 1016})
        res = wgu.update([1, 2], log=lambda s: None, run=wsl, startfile=lambda p: None, data=self.data)
        self.assertFalse(res.ok)
        self.assertIn("не удалось", res.lines[0])

    def test_apt_script_only_touches_the_claude_source_and_puts_the_wrapper_back(self):
        s = wgu.apt_script(1017)
        self.assertIn("socks5h://127.0.0.1:1017", s)
        self.assertIn("Dir::Etc::sourceparts=-", s)
        self.assertIn("--only-upgrade", s)
        self.assertIn("ln -sf /usr/local/bin/claude-desktop /usr/bin/claude-desktop", s)


class Buttons(unittest.TestCase):
    """The texts the user asked for: «☑ Выделить» (violet outline), the menu item, the bulk button."""

    def test_i18n(self):
        import i18n
        ru = i18n.TRANSLATIONS["ru"] if hasattr(i18n, "TRANSLATIONS") else None
        if ru is None:
            self.skipTest("no TRANSLATIONS table")
        self.assertEqual(ru["btn_select_mode"], "☑ Выделить")
        self.assertEqual(ru["sp_ctx_update_wsl_gui"], "⬆ Обновить GUI_WSL версию")
        self.assertIn("GUI_WSL", ru["btn_update_wsl_gui"])


if __name__ == "__main__":
    unittest.main()
