"""Option "Create Vendor instance shortcuts on the Desktop" (settings.json vendor_desktop_shortcuts,
SYSTEM_PROFILE_SPEC.md 5): the Vendor C set installers put {L}_CLI / {L}_GUI / {L}_WSL_CLI on the Desktop only
with it on; the ink folders always get them; the flag travels in backups and comes back on restore."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "new_claude"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import backup_manager
import settings_manager
import system_profiles as sp
import add_vendor_c_cli_instance as cli
import add_vendor_c_wslcli_instance as wslcli
from tests import helpers

KEY = sp.DESKTOP_SHORTCUTS_KEY


class _Dirs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vless_desk_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.desktop, self.ink1, self.ink2 = (self.tmp / n for n in ("Desktop", "ink1", "ink2"))
        p = mock.patch.object(sp, "SHORTCUT_DIRS", (self.desktop, self.ink1, self.ink2))
        p.start()
        self.addCleanup(p.stop)
        old = settings_manager.get_setting(KEY, True)
        self.addCleanup(settings_manager.set_setting, KEY, old)


class FlagTest(_Dirs):
    def test_default_is_on_and_keeps_the_desktop(self):
        self.assertIs(settings_manager.DEFAULT_SETTINGS[KEY], True)
        settings_manager.set_setting(KEY, True)
        self.assertEqual(sp.create_shortcut_dirs(), [self.desktop, self.ink1, self.ink2])

    def test_off_leaves_only_the_ink_folders(self):
        settings_manager.set_setting(KEY, False)
        self.assertFalse(sp.desktop_shortcuts_enabled())
        self.assertEqual(sp.create_shortcut_dirs(), [self.ink1, self.ink2])
        self.assertEqual(len(sp.SHORTCUT_DIRS), 3)               # search / rename still look on the Desktop

    def test_flag_travels_in_backups_and_comes_back_on_restore(self):
        settings_manager.set_setting(KEY, False)
        with zipfile.ZipFile(io.BytesIO(backup_manager.create_backup_archive())) as zf:
            self.assertIs(json.loads(zf.read("settings.json"))[KEY], False)
        out = Path(tempfile.mkdtemp(prefix="vless_desk_bak_"))
        self.addCleanup(shutil.rmtree, out, True)
        hbak = backup_manager.export_encrypted_backup("Pwd-12345!", out)
        settings_manager.set_setting(KEY, True)
        backup_manager.restore_encrypted_backup(hbak, "Pwd-12345!")
        self.assertIs(settings_manager.get_setting(KEY, True), False)


class InstallersTest(_Dirs):
    def _cli_targets(self):
        """Shortcut paths the CLI installer's PowerShell script would create (PowerShell itself not run)."""
        seen = {}

        def fake(cmd, *a, **k):
            seen["ps"] = Path(cmd[-1]).read_text(encoding="utf-8-sig")
            return 0

        with mock.patch.dict(os.environ, {"TEMP": str(self.tmp)}), \
             mock.patch.object(cli.subprocess, "check_call", side_effect=fake):
            cli.create_cli_shortcut("7_CLI", str(self.tmp / "Vendor_C_Socket_1308.bat"), "x.ico")
        return seen["ps"]

    def test_cli_installer_follows_the_flag(self):
        settings_manager.set_setting(KEY, True)
        ps = self._cli_targets()
        self.assertIn(str(self.desktop / "7_CLI.lnk"), ps)
        settings_manager.set_setting(KEY, False)
        ps = self._cli_targets()
        self.assertNotIn(str(self.desktop / "7_CLI.lnk"), ps)
        self.assertIn(str(self.ink1 / "7_CLI.lnk"), ps)
        self.assertIn(str(self.ink2 / "7_CLI.lnk"), ps)

    def test_wslcli_installer_follows_the_flag(self):
        settings_manager.set_setting(KEY, False)
        with mock.patch.object(wslcli.subprocess, "run"), mock.patch.object(wslcli.os, "remove"):
            made = wslcli.create_shortcuts("7_WSL_CLI", r"C:\x\Vendor_C_WslCli_7.bat", "x.ico")
        self.assertEqual(made, [str(self.ink1 / "7_WSL_CLI.lnk"), str(self.ink2 / "7_WSL_CLI.lnk")])
        self.assertFalse(self.desktop.exists())                   # not even the folder is made

    @unittest.skipUnless(shutil.which("powershell.exe"), "Windows PowerShell")
    def test_gui_shortcut_script_skips_the_desktop_with_nodesktop(self):
        """create_desktop_shortcut.ps1 (used by add_vendor_c_gui_instance.py) run for real on temp folders."""
        src = (ROOT / "new_claude" / "create_desktop_shortcut.ps1").read_text(encoding="utf-8")
        src = (src.replace("[Environment]::GetFolderPath('Desktop')", f"'{self.desktop}'")
                  .replace('"C:\\MyFiles\\Proxy\\ink"', f'"{self.ink1}"')
                  .replace('"C:\\proj\\vless2socks\\proxys\\ink"', f'"{self.ink2}"')
                  .replace('Start-Process "ie4uinit.exe"', "#"))
        self.assertNotIn("C:\\MyFiles\\Proxy\\ink", src)
        self.desktop.mkdir()
        script = self.tmp / "sc.ps1"
        script.write_text(src, encoding="utf-8-sig")
        base = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-InstanceId", "7", "-VbsPath", "C:\\x\\run_claude_gui_7.vbs", "-IconPath", "C:\\x\\x.ico"]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(base + ["-ShortcutName", "7_GUI", "-NoDesktop"], check=True, capture_output=True,
                       creationflags=flags, timeout=60)
        self.assertFalse((self.desktop / "7_GUI.lnk").exists())
        self.assertTrue((self.ink1 / "7_GUI.lnk").exists())
        self.assertTrue((self.ink2 / "7_GUI.lnk").exists())
        subprocess.run(base + ["-ShortcutName", "8_GUI"], check=True, capture_output=True,
                       creationflags=flags, timeout=60)
        self.assertTrue((self.desktop / "8_GUI.lnk").exists())


class OptionTest(unittest.TestCase):
    """The checkbox moved from the host's Options to the ⚙ menu of mod "profiles" (stage 4); same settings key."""

    def setUp(self):
        import profiles_console as pc
        tmp = Path(tempfile.mkdtemp(prefix="vless_desktop_opt_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for p in helpers.console_patches(pc) + [mock.patch.object(settings_manager, "SETTINGS_FILE", tmp / "s.json")]:
            p.start()
            self.addCleanup(p.stop)
        self.app = pc.ProfilesConsole(background=True)
        self.addCleanup(self.app.root.destroy)

    def test_option_checkbox_writes_the_flag(self):
        self.app.desktop_var = __import__("tkinter").BooleanVar(master=self.app.root, value=False)
        self.app.toggle_desktop_shortcuts()
        self.assertIs(settings_manager.get_setting(KEY, True), False)
        self.app.desktop_var.set(True)
        self.app.toggle_desktop_shortcuts()
        self.assertIs(settings_manager.get_setting(KEY, False), True)


if __name__ == "__main__":
    unittest.main()
