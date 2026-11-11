"""vless2socks/ink/shortcuts.py runs powershell / cmd / ie4uinit without a console window.

Regression 10.11.2026: adding a proxy (one or a .conf batch) flashed a Windows console per
"Chrome Socket <port>.lnk" (chrome_launch.ensure_instance -> create_or_update_shortcut).
"""

import subprocess
import sys
import unittest
from unittest import mock

from vless2socks.ink import shortcuts


@unittest.skipUnless(sys.platform == "win32", "console windows exist only on Windows")
class ShortcutsNoConsoleTest(unittest.TestCase):
    def _calls(self, fn, *args):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(shortcuts.subprocess, "run", return_value=done) as run:
            fn(*args)
        return run.call_args_list

    def assert_hidden(self, calls):
        self.assertTrue(calls)
        for call in calls:
            self.assertTrue(call.kwargs.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW, call)
            self.assertIsNotNone(call.kwargs.get("startupinfo"), call)

    def test_create_shortcut_hidden(self):
        self.assert_hidden(self._calls(shortcuts.create_or_update_shortcut, r"C:\nowhere\x.lnk", r"C:\x.bat"))

    def test_flush_icon_cache_hidden(self):
        self.assert_hidden(self._calls(shortcuts.flush_icon_cache))

    def test_folder_alias_hidden(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assert_hidden(self._calls(shortcuts.ensure_folder_aliases, d))


if __name__ == "__main__":
    unittest.main()
