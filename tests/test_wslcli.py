"""WSL CLI Claude N (new_claude/add_vendor_c_wslcli_instance.py, SYSTEM_PROFILE_SPEC.md 18): names, launcher,
Windows bat with the IP check, shortcut renaming and the profile card."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "new_claude"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import system_profiles as sp
import add_vendor_c_wslcli_instance as w
from tests.test_system_profile_gui import _Base


class NamesTest(unittest.TestCase):
    def test_three_parts_of_a_systemprofile(self):
        self.assertEqual(sp.shortcut_name("cli", 2, 4), "2_CLI.lnk")
        self.assertEqual(sp.shortcut_name("gui", 2, 4), "2_GUI.lnk")
        self.assertEqual(sp.shortcut_name("wslcli", 2, 4), "2_WSL_CLI.lnk")
        self.assertEqual(sp.SHORTCUT_RE.match("2_WSL_CLI.lnk").group(2), "WSL_CLI")
        self.assertEqual(sp.wslcli_bat(4).name, "Vendor_C_WslCli_4.bat")

    def test_rename_moves_wslcli_shortcuts_too(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            for name in ("1_CLI.lnk", "1_GUI.lnk", "1_WSL_CLI.lnk"):
                (tmp / name).write_text("x")
            sp.rename_shortcuts({4: (1, 3)}, dirs=[tmp])
            self.assertEqual(sorted(f.name for f in tmp.iterdir()),
                             ["3_CLI.lnk", "3_GUI.lnk", "3_WSL_CLI.lnk"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class LauncherTest(unittest.TestCase):
    def test_launcher_goes_only_through_the_pinned_node(self):
        text = w.render_launcher(4, 1018, 11018, "ubuntu")
        for needle in ("HTTPS_PROXY='http://127.0.0.1:11018'", "ALL_PROXY='socks5h://127.0.0.1:1018'",
                       'HOME="/home/ubuntu/.claude-4"', "/home/ubuntu/WslCli-Profile-4",
                       "-x \"http://127.0.0.1:11018\" https://api.ipify.org", "[BLOCKED]",
                       "exec claude --dangerously-skip-permissions"):
            self.assertIn(needle, text)
        self.assertNotIn("{", text.split("\n", 1)[0])
        self.assertNotIn("{INSTANCE_ID}", text)

    def test_windows_bat_checks_the_ip_with_the_toast_first(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            with mock.patch.object(w, "PROXY_DIR", str(tmp)), mock.patch.object(w, "PROXYS_REPO", str(tmp / "repo")), \
                 mock.patch.object(sp, "CLI_BAT_DIR", tmp):
                bat = w.write_windows_bat("Ubuntu-24.04", "ubuntu", 4, 1018)
            text = Path(bat).read_text("utf-8")
            check = text.index('verify_and_notify.py" --port 1018 --app "Vendor C WSL CLI" --profile 4')
            launch = text.index("wsl.exe -d Ubuntu-24.04 -u ubuntu -- bash -l /usr/local/bin/claude-cli-4")
            self.assertLess(check, launch)
            self.assertIn("exit /b 1", text[check:launch])
            self.assertTrue((tmp / "repo" / "Vendor_C_WslCli_4.bat").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CardTest(_Base):
    def test_card_shows_wsl_cli_state(self):
        node = self.add_proxy(1018, "SystemProxy4")
        d = sp.empty()
        sp.create(d, pid=4, logical=2)
        sp.pin(d, 4, 1018, self.nodes())
        self.app.system_profiles_data = d
        texts = [b[0] for b in self.app._sp_card_model(d["profiles"][0]).badges]
        self.assertIn(" WSL-CLI – ", texts)
        (sp.CLI_BAT_DIR).mkdir(exist_ok=True)
        sp.wslcli_bat(4).write_text("x")
        texts = [b[0] for b in self.app._sp_card_model(d["profiles"][0]).badges]
        self.assertIn(" WSL-CLI ✓ ", texts)

    def test_wsl_cli_badge_comes_first(self):
        self.add_proxy(1018, "SystemProxy4")
        d = sp.empty()
        sp.create(d, pid=4, logical=2)
        sp.pin(d, 4, 1018, self.nodes())
        self.app.system_profiles_data = d
        texts = [b[0].strip().split(" ")[0] for b in self.app._sp_card_model(d["profiles"][0]).badges]
        comps = [x for x in texts if x in ("WSL-CLI", "CLI", "GUI")]
        self.assertEqual(comps, ["WSL-CLI", "CLI", "GUI"])

    def test_installed_badges_open_their_shortcuts(self):
        self.add_proxy(1018, "SystemProxy4")
        d = sp.empty()
        sp.create(d, pid=4, logical=2)
        sp.pin(d, 4, 1018, self.nodes())
        self.app.system_profiles_data = d
        sp.CLI_BAT_DIR.mkdir(exist_ok=True)
        sp.wslcli_bat(4).write_text("x")
        m = self.app._sp_card_model(d["profiles"][0])
        wsl_idx = next(i for i, b in enumerate(m.badges) if b[0] == " WSL-CLI ✓ ")
        self.assertIn(wsl_idx, m.badge_clicks)
        for i, b in enumerate(m.badges):                 # not installed - not clickable
            if b[0].endswith("– "):
                self.assertNotIn(i, m.badge_clicks)
        shortcuts = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, shortcuts, True)
        (shortcuts / "2_WSL_CLI.lnk").write_bytes(b"x")
        with mock.patch.object(sp, "SHORTCUT_DIRS", (shortcuts,)), \
             mock.patch.object(sp, "load", return_value=d), \
             mock.patch("os.startfile", create=True) as start:
            m.badge_clicks[wsl_idx]()
            start.assert_called_once_with(str(shortcuts / "2_WSL_CLI.lnk"))
        self.assertEqual(sp.find_shortcut("gui", 2, (shortcuts,)), None)


if __name__ == "__main__":
    unittest.main()
