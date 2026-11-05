"""External callers after stage 4 of the mods (MODS_STAGE4_PLAN.md 5.E item 3): the scripts and generated .bat files
run these files by path from any folder, and the moved modules must still be found; with the host or the mod down
they fall back to the file (a relayed command answers UNKNOWN) instead of failing.

Nothing here reaches the running app: the subprocess checks only import the scripts or ask for --help, and
`vendor_c_sync.py --port 1` stops before IPC (no SystemProfile on port 1, the file is only read); the fallbacks run
in this process on a temp store with the IPC client mocked."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "new_claude") not in sys.path:
    sys.path.insert(0, str(ROOT / "new_claude"))

import repin_system_profile as rp
import system_profiles as sp
import vendor_c_accounts as vca

PYTHON = sys.executable
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CLAUDE = ("add_vendor_c_cli_instance", "add_vendor_c_gui_instance", "add_vendor_c_wslcli_instance",
              "migrate_system_profiles", "reinstall_vendor_c_socket", "remove_vendor_c_socket",
              "rename_profile_shortcuts", "repin_system_profile", "verify_and_notify")
IMPORT_BY_PATH = """
import importlib.util, os, sys
path = sys.argv[1]
sys.path.insert(0, os.path.dirname(path))              # what `python <path>` does
spec = importlib.util.spec_from_file_location("script_under_test", path)
spec.loader.exec_module(importlib.util.module_from_spec(spec))
"""


class FromAnotherFolder(unittest.TestCase):
    def setUp(self):
        self.cwd = tempfile.mkdtemp(prefix="vless_scripts_cwd_")
        self.addCleanup(shutil.rmtree, self.cwd, True)
        self.env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        self.env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")

    def run_python(self, *args):
        return subprocess.run([PYTHON, *map(str, args)], cwd=self.cwd, env=self.env, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=60, creationflags=FLAGS)

    def test_new_claude_scripts_find_the_moved_modules(self):
        for name in NEW_CLAUDE:
            with self.subTest(script=name):
                r = self.run_python("-c", IMPORT_BY_PATH, ROOT / "new_claude" / f"{name}.py")
                self.assertEqual(r.returncode, 0, r.stderr[-800:])

    def test_root_shims_start(self):
        for name in ("vendor_c_sync.py", "claude_account_sync.py"):
            with self.subTest(script=name):
                r = self.run_python(ROOT / name, "--help")
                self.assertEqual(r.returncode, 0, r.stderr[-800:])
                self.assertIn("--port", r.stdout)

    def test_repin_script_starts(self):
        r = self.run_python(ROOT / "new_claude" / "repin_system_profile.py", "--help")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertIn("--profile", r.stdout)

    def test_sync_of_a_port_without_a_profile_writes_nothing(self):
        r = self.run_python(ROOT / "vendor_c_sync.py", "--port", 1)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertIn("нет SystemProfile", r.stdout)


class HostOrModDown(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="vless_scripts_store_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        p = mock.patch.object(sp, "STORE_FILE", tmp / "system_profiles.json")
        p.start()
        self.addCleanup(p.stop)
        d = sp.empty()
        sp.create(d, pid=4, logical=4)
        sp.pin(d, 4, 1018, [{"listen": "127.0.0.1:1018", "system_proxy": True, "name": "n", "sid": "Proxy-4"}])
        sp.save(d)
        info = {"port": 1018, "profile_id": 4, "email": "a@b.c", "logged_in": True}
        p = mock.patch.object(vca, "get_vendor_c_account_for_port", side_effect=lambda port: dict(info))
        p.start()
        self.addCleanup(p.stop)

    def sync(self, **ipc):
        with mock.patch("vless2socks.ipc_server.send_ipc_request", **ipc) as send:
            result = vca.sync_vendor_c_account(1018)
        send.assert_called_once_with("SP_SET_EMAIL 4 a@b.c")
        return result

    def test_sync_writes_the_file_when_nobody_answers(self):
        self.assertEqual(self.sync(return_value=None)["stored"], "file")
        self.assertEqual(sp.get(sp.load(), 4)["email"], "a@b.c")

    def test_sync_writes_the_file_when_the_mod_is_down(self):
        self.assertEqual(self.sync(return_value="UNKNOWN")["stored"], "file")     # the host's relay answer
        self.assertEqual(sp.get(sp.load(), 4)["email"], "a@b.c")

    def test_sync_survives_a_broken_connection(self):
        self.assertEqual(self.sync(side_effect=OSError("refused"))["stored"], "file")

    def test_sync_leaves_the_file_to_a_running_mod(self):
        self.assertEqual(self.sync(return_value=json.dumps({"ok": True}))["stored"], "gui")
        self.assertEqual(sp.get(sp.load(), 4)["email"], "")

    def test_repin_goes_to_the_file_when_nobody_answers(self):
        for reply in (None, "UNKNOWN"):
            with mock.patch.object(rp, "send_ipc_request", return_value=reply):
                self.assertIsNone(rp.gui_call("GET_SYSTEM_PROFILES"))

    def test_repin_reads_the_relayed_reply(self):
        with mock.patch.object(rp, "send_ipc_request", return_value='{"ok": true, "profiles": []}'):
            self.assertEqual(rp.gui_call("GET_SYSTEM_PROFILES"), {"ok": True, "profiles": []})


if __name__ == "__main__":
    unittest.main()
