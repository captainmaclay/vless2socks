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

import cards
import system_profiles as sp
import add_vendor_c_wslcli_instance as w
from tests.gui_base import _Base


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
    """The profile card of mod "profiles" (mods/profiles/cards.py): the WSL-CLI part."""

    def profile(self):
        self.add_proxy(1018, "SystemProxy4")
        d = sp.empty()
        sp.create(d, pid=4, logical=2)
        sp.pin(d, 4, 1018, self.nodes())
        sp.save(d)
        return d["profiles"][0]

    def test_card_shows_wsl_cli_state(self):
        p = self.profile()
        self.assertIn(" WSL-CLI – ", [b["text"] for b in cards.card_of(p, "ru")["badges"]])
        sp.CLI_BAT_DIR.mkdir(exist_ok=True)
        sp.wslcli_bat(4).write_text("x")
        self.assertIn(" WSL-CLI ✓ ", [b["text"] for b in cards.card_of(p, "ru")["badges"]])

    def test_wsl_cli_badge_comes_first(self):
        texts = [b["text"].strip().split(" ")[0] for b in cards.card_of(self.profile(), "ru")["badges"]]
        self.assertEqual([x for x in texts if x in ("WSL-CLI", "CLI", "GUI")], ["WSL-CLI", "CLI", "GUI"])

    def test_installed_badges_open_their_shortcuts(self):
        p = self.profile()
        sp.CLI_BAT_DIR.mkdir(exist_ok=True)
        sp.wslcli_bat(4).write_text("x")
        badges = cards.card_of(p, "ru")["badges"]
        wsl = next(b for b in badges if b["text"] == " WSL-CLI ✓ ")
        self.assertEqual(wsl["action"], {"kind": "mod", "id": "open_component", "args": [4, "wslcli"]})
        for b in badges:                                 # not installed - not clickable
            if b["text"].endswith("– "):
                self.assertIsNone(b["action"])
        shortcuts = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, shortcuts, True)
        (shortcuts / "2_WSL_CLI.lnk").write_bytes(b"x")
        with mock.patch.object(sp, "SHORTCUT_DIRS", (shortcuts,)), \
             mock.patch("os.startfile", create=True) as start:
            self.assertTrue(self.dialogs().dispatch({"card": "4", "id": "open_component", "args": [4, "wslcli"]}))
            start.assert_called_once_with(str(shortcuts / "2_WSL_CLI.lnk"))
        self.assertEqual(sp.find_shortcut("gui", 2, (shortcuts,)), None)


if __name__ == "__main__":
    unittest.main()
