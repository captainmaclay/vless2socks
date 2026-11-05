"""Claude Code session markers do not reach the CLI instances (04.11.2026: "Transcript saving is off -
inherited CLAUDE_CODE_CHILD_SESSION marker" in an instance started from the Profiles console)."""

import re
import unittest
from pathlib import Path
from unittest import mock

from vless2socks import session_env

ROOT = Path(__file__).resolve().parent.parent
FRESH_BAT = ROOT / "new_claude" / "fresh_claude_session.bat"
CALL_RE = re.compile(r'^call "C:\\MyFiles\\vless2socks\\new_claude\\fresh_claude_session\.bat"\s*$', re.M)


class ScrubTest(unittest.TestCase):
    def test_markers_go_config_dir_and_user_settings_stay(self):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_ENTRYPOINT": "cli",
               "CLAUDE_CODE_SESSION_ID": "x", "CLAUDE_CODE_SESSION_ATTENDED": "1",
               "CLAUDE_CODE_MESSAGING_SOCKET": "p", "CLAUDE_CODE_MESSAGING_TOKEN": "t", "CLAUDE_PID": "1",
               "CLAUDE_CONFIG_DIR": r"C:\Users\A\.claude-6", "CLAUDE_SECURESTORAGE_CONFIG_DIR": r"C:\x",
               "CLAUDE_CODE_USE_BEDROCK": "1", "HTTPS_PROXY": "http://127.0.0.1:1015", "PATH": "p"}
        removed = session_env.scrub_session_env(env)
        self.assertEqual(sorted(env), ["CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CONFIG_DIR",
                                       "CLAUDE_SECURESTORAGE_CONFIG_DIR", "HTTPS_PROXY", "PATH"])
        self.assertIn("CLAUDE_CODE_CHILD_SESSION", removed)

    def test_tool_shell_vars_go_only_with_the_markers(self):
        """White logo: NO_COLOR=1 of Claude's tool shell came along with the markers."""
        env = {"CLAUDECODE": "1", "NO_COLOR": "1", "GIT_EDITOR": "true", "AI_AGENT": "x",
               "NoDefaultCurrentDirectoryInExePath": "1", "PATH": "p"}
        session_env.scrub_session_env(env)
        self.assertEqual(env, {"PATH": "p"})
        own = {"NO_COLOR": "1", "GIT_EDITOR": "vim"}                  # set by the user, no session markers
        session_env.scrub_session_env(own)
        self.assertEqual(own, {"NO_COLOR": "1", "GIT_EDITOR": "vim"})

    def test_case_insensitive_like_windows(self):
        env = {"claude_code_child_session": "1"}
        session_env.scrub_session_env(env)
        self.assertEqual(env, {})

    def test_console_and_gui_scrub_at_start(self):
        import profiles_console as pc
        with mock.patch.dict("os.environ", {"CLAUDE_CODE_CHILD_SESSION": "1"}), \
                mock.patch.object(pc, "send_console", return_value="OK"):
            pc.main()                                  # "already running" path - nothing to scrub for
        src = (ROOT / "mods" / "profiles" / "profiles_console.py").read_text(encoding="utf-8")
        self.assertIn("scrub_session_env()", src.split("def main(argv: Optional[list] = None) -> int:")[1])
        gui_main = (ROOT / "gui.py").read_text(encoding="utf-8").split("\ndef main():")[1]
        self.assertLess(gui_main.index("scrub_session_env()"), gui_main.index("--profiles-console"))


class BatTest(unittest.TestCase):
    def test_reset_bat_has_no_setlocal_and_the_same_list(self):
        text = FRESH_BAT.read_text(encoding="utf-8")
        self.assertNotIn("setlocal", text.lower().replace("no setlocal", ""))
        self.assertIn(b"\r\n", FRESH_BAT.read_bytes())                # cmd.exe needs CRLF
        for name in session_env.SESSION_MARKERS:
            self.assertIn(f'set "{name}="', text)
        for prefix in session_env.SESSION_PREFIXES:
            self.assertIn(prefix, text)
        tool_line = next(line for line in text.splitlines() if "NO_COLOR" in line and line.startswith("for"))
        self.assertEqual({w.upper() for w in tool_line.split("(")[1].split(")")[0].split()},
                         set(session_env.TOOL_SHELL_VARS))

    def test_every_cli_bat_resets_right_before_claude_exe(self):
        bats = [b for b in (ROOT / "proxys").glob("*.bat") if "claude.exe" in b.read_text(encoding="utf-8")]
        self.assertTrue(bats)
        for bat in bats:
            with self.subTest(bat=bat.name):
                lines = bat.read_text(encoding="utf-8").splitlines()
                i = next(n for n, line in enumerate(lines) if line.startswith('"') and "claude.exe" in line)
                self.assertRegex(lines[i - 1], CALL_RE)

    def test_generators_write_the_reset(self):
        for path in (ROOT / "new_claude" / "add_vendor_c_cli_instance.py",
                     ROOT / "setup_helpers" / "06_setup_vendor_c_claude_cli.ps1"):
            with self.subTest(file=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertLess(text.index("fresh_claude_session.bat"), text.index("--dangerously-skip-permissions %*"))


if __name__ == "__main__":
    unittest.main()
