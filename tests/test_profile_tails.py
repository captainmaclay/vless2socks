"""Tails of deleted SystemProfiles (profile_tails.py, SYSTEM_PROFILE_SPEC.md 23): background cleanup with backup,
the number locked until nothing is left, reuse of the number, the tails log (also in backups and restores),
Options -> Advanced."""

import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backup_manager
import gui
import profile_tails as pt
import system_profiles as sp
from tests.test_system_profile_gui import _Base


class _TailsDirs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vless_tails_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.proxy = self.tmp / "Proxy"
        self.herdr = self.tmp / "herdr"
        for d in (self.home / "Downloads", self.proxy, self.herdr):
            d.mkdir(parents=True)
        for p in (mock.patch.object(sp, "USER_HOME", self.home), mock.patch.object(sp, "GUI_VBS_DIR", self.herdr),
                  mock.patch.object(pt, "PROXY_DIRS", (self.proxy,)),
                  mock.patch.object(pt, "BACKUP_ROOT", self.tmp / "backup"),
                  mock.patch.object(pt, "TAILS_LOG", self.tmp / "logs" / "profile_tails.log"),
                  mock.patch.object(pt, "SKILLS_SOURCES", self.tmp / "sources.json")):
            p.start()
            self.addCleanup(p.stop)

    def make_set(self, pid, port):
        (self.home / f".claude-{pid}").mkdir()
        (self.home / f".claude-{pid}" / ".credentials.json").write_text("{}")
        (self.home / "Downloads" / f"Cli-Profile-{pid}").mkdir()
        (self.proxy / f"Vendor_C_Socket_{port}.bat").write_text(
            f'set CLAUDE_CONFIG_DIR=%USERPROFILE%\\.claude-{pid}\ncd /d "%USERPROFILE%\\Downloads\\Cli-Profile-{pid}"')
        (self.proxy / f"Vendor_C_WslCli_{pid}.bat").write_text("x")
        (self.herdr / f"run_claude_gui_{pid}.vbs").write_text("x")


class ScanAndClean(_TailsDirs):
    def test_scan_finds_the_set_by_number_only(self):
        self.make_set(7, 1308)
        self.make_set(17, 1309)                      # 17 must not be taken for 7
        (self.proxy / "Vendor_C_Socket_1310.bat").write_text("set CLAUDE_CONFIG_DIR=%USERPROFILE%\\.claude-70")
        kinds = sorted((t["kind"], Path(t["path"]).name) for t in pt.scan(7, shortcuts=[]))
        self.assertEqual(kinds, [("bat", "Vendor_C_Socket_1308.bat"), ("bat", "Vendor_C_WslCli_7.bat"),
                                 ("vbs", "run_claude_gui_7.vbs"), ("win_profile", ".claude-7"),
                                 ("win_workdir", "Cli-Profile-7")])

    def test_shortcuts_and_skills_are_tails(self):
        self.make_set(7, 1308)
        (self.tmp / "sources.json").write_text(json.dumps({"claude_homes": ["~/.claude-6", "~/.claude-7"]}))
        lnk = [{"path": str(self.tmp / "7_CLI.lnk"), "target": str(self.proxy / "Vendor_C_Socket_1308.bat"), "args": ""},
               {"path": str(self.tmp / "6_CLI.lnk"), "target": str(self.proxy / "Vendor_C_Socket_1306.bat"), "args": ""}]
        tails = pt.scan(7, shortcuts=lnk)
        self.assertIn(("shortcut", str(self.tmp / "7_CLI.lnk")), [(t["kind"], t["path"]) for t in tails])
        self.assertNotIn(str(self.tmp / "6_CLI.lnk"), [t["path"] for t in tails])
        self.assertIn("skills", [t["kind"] for t in tails])

    def test_run_backs_up_removes_and_rescans(self):
        self.make_set(7, 1308)
        res = pt.run(7, shortcuts=[])
        self.assertEqual(res["state"], "clean")
        self.assertEqual(pt.scan(7, shortcuts=[]), [])
        backup = Path(res["backup"])
        self.assertTrue((backup / ".claude-7" / ".credentials.json").exists())     # data kept in the backup
        self.assertTrue((backup / "Cli-Profile-7").is_dir())
        self.assertTrue((backup / "launchers" / "Vendor_C_Socket_1308.bat").exists())

    def test_a_tail_in_use_stays_locked_and_is_logged(self):
        self.make_set(7, 1308)
        real_move = pt._move_to

        def busy(backup, path):
            if path.name == "Cli-Profile-7":
                raise PermissionError(32, "The process cannot access the file")
            return real_move(backup, path)

        with mock.patch.object(pt, "_move_to", side_effect=busy):
            res = pt.run(7, shortcuts=[])
        self.assertEqual(res["state"], "stuck")
        self.assertEqual([(t["kind"], Path(t["path"]).name) for t in res["tails"]], [("win_workdir", "Cli-Profile-7")])
        self.assertIn("занят", res["tails"][0]["note"])
        pt.log_result(7, res, "удаление профиля")
        log = pt.read_log()
        self.assertIn("Profile-7: stuck", log)
        self.assertIn("Cli-Profile-7", log)
        self.assertIn("почему осталось", log)
        self.assertIn("рабочая папка CLI", log)

    def test_running_set_is_not_touched(self):
        self.make_set(7, 1308)
        with mock.patch.object(pt, "scan_wsl", return_value=[pt._tail("running", "claude-gui-7", "WSL", "wsl")]):
            res = pt.run(7, shortcuts=[])
        self.assertEqual(res["state"], "busy")
        self.assertTrue((self.home / ".claude-7").is_dir())

    def test_wsl_paths_outside_the_profile_are_never_removed(self):
        with mock.patch.object(pt, "WSL_ENABLED", True), mock.patch.object(pt, "_wsl") as wsl:
            left = pt._clean_wsl(7, [pt._tail("wsl_home", "/home/ubuntu", side="wsl")], self.tmp / "b")
        wsl.assert_not_called()
        self.assertEqual(len(left), 1)

    def test_cleanup_prompt_lists_the_locked_numbers(self):
        text = pt.cleanup_prompt([{"id": 7, "state": "stuck", "tails": [pt._tail("win_workdir", "C:/x/Cli-Profile-7", "занят")]}])
        self.assertIn("Profile-7", text)
        self.assertIn("profile_tails.py --scan N", text)
        self.assertIn(str(pt.TAILS_LOG), text)
        self.assertNotIn("{{", text)
        self.assertNotIn("<!--", text)


class NumbersAndLock(unittest.TestCase):
    def test_deleted_number_is_locked_then_reused(self):
        d = sp.empty()
        for _ in range(3):
            sp.create(d)
        sp.delete(d, 2)
        self.assertEqual(sp.locked_ids(d), {2})
        self.assertEqual(sp.create(d)["id"], 4)                      # 2 is locked: not given out
        with self.assertRaises(sp.SystemProfileError):
            sp.create(d, pid=2)
        self.assertFalse(sp.tails_result(d, 2, {"state": "stuck", "tails": [{"kind": "x", "path": "p"}]}))
        self.assertEqual(sp.retired_entry(d, 2)["state"], "stuck")
        self.assertTrue(sp.tails_result(d, 2, {"state": "clean", "tails": []}))
        self.assertEqual(sp.create(d)["id"], 2)                      # clean: the number is free again
        self.assertEqual(sp.validate(d), [])


class BackupCarriesTheLog(unittest.TestCase):
    def test_tails_log_in_backup_and_restore(self):
        tmp = Path(tempfile.mkdtemp(prefix="vless_tails_bak_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp / "logs" / "profile_tails.log"
        log.parent.mkdir()
        log.write_text("=== Profile-7: stuck\n", encoding="utf-8")
        with mock.patch.object(backup_manager, "TAILS_LOG_FILE", log), mock.patch.object(backup_manager, "ROOT_DIR", tmp):
            data = backup_manager.create_backup_archive()
            self.assertIn("logs/profile_tails.log", zipfile.ZipFile(io.BytesIO(data)).namelist())
            path = backup_manager.export_encrypted_backup("pw", dest_dir=tmp)
            log.unlink()
            backup_manager.restore_encrypted_backup(path, "pw")
        self.assertEqual(log.read_text(encoding="utf-8"), "=== Profile-7: stuck\n")


class GuiDeleteAndAdvanced(_Base):
    def setUp(self):
        super().setUp()
        self.home = Path(sp.USER_HOME)
        self.home.mkdir(parents=True, exist_ok=True)

    def _sync(self, pid):
        """_sp_tails_check without threads."""
        res = pt.run(pid, shortcuts=[])
        pt.log_result(pid, res, "test")
        self.app._sp_tails_done(pid, res)

    def test_delete_locks_cleans_and_frees_the_number(self):
        d = sp.empty()
        sp.create(d)
        sp.save(d)
        self.app.system_profiles_data = sp.load()
        (self.home / ".claude-1").mkdir(exist_ok=True)
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True), \
                mock.patch.object(sp, "running_set_processes", return_value=[]), \
                mock.patch.object(gui.threading, "Thread") as thread, \
                mock.patch.object(self.app, "_sp_tails_check") as check:
            self.app._sp_delete(1)
            thread.call_args.kwargs["target"]()                      # the process check
            self.app.update()
        check.assert_called_once()
        self.assertEqual(sp.load()["profiles"], [])
        self.assertEqual(sp.locked_ids(sp.load()), {1})
        self._sync(1)
        self.assertEqual(sp.locked_ids(sp.load()), set())
        self.assertFalse((self.home / ".claude-1").exists())
        self.app._sp_create()
        self.assertEqual([p["id"] for p in sp.load()["profiles"]], [1])     # the number is given again

    def test_running_set_blocks_delete(self):
        d = sp.empty()
        sp.create(d)
        sp.save(d)
        self.app.system_profiles_data = sp.load()
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True), \
                mock.patch.object(sp, "running_set_processes", return_value=["Windows: CLI uses .claude-1"]), \
                mock.patch.object(gui.threading, "Thread") as thread:
            self.app._sp_delete(1)
            thread.call_args.kwargs["target"]()
            self.app.update()
        self.assertEqual([p["id"] for p in sp.load()["profiles"]], [1])

    def test_create_skips_a_number_with_tails_on_disk(self):
        self.app.system_profiles_data = sp.load()
        (self.home / ".claude-1").mkdir(exist_ok=True)               # an older Profile-1 left something
        self.app._sp_create()
        data = sp.load()
        self.assertEqual([p["id"] for p in data["profiles"]], [2])
        self.assertEqual(sp.retired_entry(data, 1)["state"], "stuck")
        self.assertIn("номер пропущен", pt.read_log())

    def test_advanced_panel_shows_locked_numbers_log_and_prompt(self):
        import tkinter as tk
        d = sp.empty()
        sp.lock_id(d, 7, "stuck", [pt._tail("win_workdir", "C:/Users/x/Downloads/Cli-Profile-7", "занят")])
        sp.save(d)
        self.app.system_profiles_data = sp.load()
        frame = tk.Frame(self.app)
        self.app._build_advanced_options(frame)
        self.assertEqual(self.app.advanced_body.winfo_manager(), "")      # spoiler closed by default
        self.app.advanced_toggle.invoke()
        self.assertEqual(self.app.advanced_body.winfo_manager(), "pack")
        self.assertIn("Profile-7", self.app.tails_status_lbl.cget("text"))
        self.assertIn("Profile-7", self.app.tails_prompt_text.get("1.0", tk.END))
        self.app.tails_copy_btn.invoke()
        self.assertIn("Cli-Profile-7", self.app.clipboard_get())


if __name__ == "__main__":
    unittest.main()
