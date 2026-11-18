"""Antigravity CLI (agy) of SystemProfile N (SYSTEM_PROFILE_SPEC.md 18.3): the shared Windows sign-in is swapped
per profile and given back to the desktop app, agy runs only through the profile's node, the launcher refuses
while another agy / Antigravity runs or the IP check fails; agy_set flag, tails .agy-N / Agy-Profile-N."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "mods" / "profiles"
for p in (str(ROOT), str(MOD)):
    if p not in sys.path:
        sys.path.insert(0, p)

import agy_launch as al  # noqa: E402
import profile_tails  # noqa: E402
import system_profiles as sp  # noqa: E402


class FakeCred:
    def __init__(self, rec=None):
        self.rec = rec

    def read(self):
        return None if self.rec is None else dict(self.rec)

    def write(self, rec):
        self.rec = dict(rec)

    def delete(self):
        self.rec = None


def rec(blob):
    return {"user": "antigravity", "blob": blob, "persist": 2, "comment": ""}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patches = [mock.patch.object(sp, "USER_HOME", self.home),
                   mock.patch.object(sp, "CLI_WORKDIR_ROOT", self.home / "VCP"),
                   mock.patch.object(sp, "GUI_VBS_DIR", self.home / "herdrCenter"),
                   mock.patch.object(al, "STATE_DIR", self.home / ".agy-profiles"),
                   mock.patch.object(al, "SKILLS_REPO", self.home / "no_skills_repo"),
                   mock.patch.object(al, "protect", lambda b: b"P" + b[::-1]),
                   mock.patch.object(al, "unprotect", lambda b: b[1:][::-1])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class SignInSwap(Base):
    def test_profile_session_keeps_the_desktop_sign_in(self):
        cred = FakeCred(rec("DESKTOP"))
        self.assertFalse(al.begin(4, cred))               # first sign-in of profile 4: credential emptied
        self.assertIsNone(cred.rec)
        self.assertEqual(al.read_state()["active"], 4)
        cred.write(rec("P4"))                             # the user signs in inside agy
        al.end(4, cred)
        self.assertEqual(cred.rec["blob"], "DESKTOP")    # the desktop app gets its own back
        self.assertEqual(al.load_slot(4)["blob"], "P4")
        self.assertEqual(al.read_state(), {})
        self.assertTrue(al.begin(4, cred))                # next time profile 4 is signed in at once
        self.assertEqual(cred.rec["blob"], "P4")
        al.end(4, cred)
        self.assertEqual(cred.rec["blob"], "DESKTOP")

    def test_profiles_never_see_each_others_sign_in(self):
        cred = FakeCred(None)
        al.begin(4, cred)
        cred.write(rec("P4"))
        al.end(4, cred)
        self.assertIsNone(cred.rec)                       # no desktop sign-in: the credential stays empty
        self.assertFalse(al.begin(7, cred))
        self.assertIsNone(cred.rec)                       # profile 7 does not get profile 4's sign-in
        cred.write(rec("P7"))
        al.end(7, cred)
        self.assertEqual(al.load_slot(4)["blob"], "P4")
        self.assertEqual(al.load_slot(7)["blob"], "P7")

    def test_cut_short_session_is_repaired_at_the_next_start(self):
        cred = FakeCred(rec("DESKTOP"))
        al.begin(4, cred)
        cred.write(rec("P4"))                             # console closed: end() never ran
        self.assertFalse(al.begin(7, cred))
        self.assertEqual(al.load_slot(4)["blob"], "P4")   # saved to profile 4, not to the desktop slot
        self.assertEqual(al.load_slot(None)["blob"], "DESKTOP")
        al.end(7, cred)
        self.assertEqual(cred.rec["blob"], "DESKTOP")

    def test_desktop_sign_in_is_never_stored_as_a_profiles(self):
        cred = FakeCred(rec("DESKTOP"))
        al.begin(4, cred)
        cred.write(rec("DESKTOP"))                        # the desktop app wrote its own during the session
        al.end(4, cred)
        self.assertIsNone(al.load_slot(4))
        al.begin(4, cred)                                 # and after a cut-short session
        al.write_state({"active": 4})
        cred.write(rec("DESKTOP"))
        al.begin(7, cred)
        self.assertIsNone(al.load_slot(4))

    def test_slot_is_encrypted_on_disk(self):
        al.save_slot(4, rec("SECRET"))
        raw = (sp.agy_home(4) / al.SLOT_NAME).read_bytes()
        self.assertNotIn(b"SECRET", raw)
        self.assertEqual(al.load_slot(4)["blob"], "SECRET")


class Launcher(Base):
    def test_env_only_through_the_profiles_node_and_own_home(self):
        base = {"HTTPS_PROXY": "http://x:1", "CLAUDE_CONFIG_DIR": "c", "PATH": "p"}
        env = al.agy_env(4, 1018, base=base)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            self.assertEqual(env[k], "http://127.0.0.1:1018")
        self.assertEqual(env["USERPROFILE"], str(self.home / ".agy-4"))
        self.assertEqual(env["KEYBRIDGE_HOME"], str(self.home / "AppData" / "Roaming" / "keyBridge"))
        self.assertEqual(env["ANTIGRAVITY_REMOTE_OOB_AUTH"], "1")
        self.assertNotIn("CLAUDE_CONFIG_DIR", env)
        self.assertEqual(env["PATH"], "p")

    def test_ensure_skills_bootstraps_new_profile_and_missing_skills(self):
        repo = self.home / "skills_repo"
        (repo / "tools").mkdir(parents=True)
        deploy = repo / "tools" / "deploy.py"
        deploy.write_text("", encoding="utf-8")
        (repo / "manifest.json").write_text(json.dumps({"skills": [
            {"name": "subagent-models", "scope": "gemini"},
            {"name": "new-gem", "scope": "gemini"},
            {"name": "skills-sync", "scope": "user"},
        ]}), encoding="utf-8")
        run = mock.Mock(return_value=mock.Mock(returncode=0))
        with mock.patch.object(al, "SKILLS_REPO", repo):
            # 1. Brand-new .agy-4 without hooks.json -> full gemini deploy
            self.assertTrue(al.ensure_skills(4, run=run))
            cmd = run.call_args[0][0]
            self.assertEqual(cmd[1:], [str(deploy), "--scope", "gemini", "--homes", str(self.home / ".agy-4")])
            self.assertEqual(run.call_args[1]["env"]["USERPROFILE"], str(self.home))

            # 2. hooks.json exists, one gemini skill missing -> deploy --only new-gem
            run.reset_mock()
            cfg = self.home / ".agy-4" / ".gemini" / "config"
            (cfg / "skills" / "subagent-models").mkdir(parents=True)
            (cfg / "hooks.json").write_text("{}", encoding="utf-8")
            self.assertTrue(al.ensure_skills(4, run=run))
            cmd2 = run.call_args[0][0]
            self.assertEqual(cmd2[1:], [str(deploy), "--scope", "gemini", "--homes", str(self.home / ".agy-4"),
                                        "--only", "new-gem"])

            # 3. All gemini skills present -> zero subprocesses
            run.reset_mock()
            (cfg / "skills" / "new-gem").mkdir(parents=True)
            self.assertTrue(al.ensure_skills(4, run=run))
            run.assert_not_called()

    def test_running_others_finds_agy_and_the_desktop_app(self):
        out = '"chrome.exe","10","Console","1","1 K"\n"Antigravity.exe","20","Console","1","1 K"\n' \
              '"agy.exe","30","Console","1","1 K"\n"agyx.exe","40","Console","1","1 K"\n'
        self.assertEqual(al.running_others(lambda: out), ["Antigravity.exe 20", "agy.exe 30"])

    def _main(self, verify=0, others=(), port=1018, wait=None, left=()):
        exe = self.home / "agy.exe"
        exe.write_text("")
        cred = FakeCred(rec("DESKTOP"))
        seen = [list(others)]                             # first check finds them, after the kill none
        self.killed = mock.Mock(return_value=list(left))
        with mock.patch.object(al.sp, "port_of_profile", return_value=port), \
             mock.patch.object(al, "AGY_EXE", exe), \
             mock.patch.object(al, "verify_ip", return_value=verify), \
             mock.patch.object(al, "running_others", side_effect=lambda *a: seen.pop(0) if seen else []), \
             mock.patch.object(al, "wait_key_or_timeout", wait or mock.Mock()), \
             mock.patch.object(al, "kill_others", self.killed), \
             mock.patch.object(al, "wait_session_handback"), \
             mock.patch.object(al, "Cred", return_value=cred), \
             mock.patch.object(al.os, "system"), \
             mock.patch("builtins.input", return_value=""), \
             mock.patch.object(al.subprocess, "call", return_value=0) as call:
            rc = al.main(["--profile", "4"])
        return rc, call, cred

    def test_agy_always_starts_with_bypass_permissions(self):
        rc, call, _cred = self._main()
        self.assertEqual(rc, 0)
        self.assertEqual(call.call_args[0][0][1:], ["--dangerously-skip-permissions", "--effort", "high"])

    def test_agy_args_bypass_once_and_not_for_subcommands(self):
        b = "--dangerously-skip-permissions"
        e = ["--effort", "high"]
        self.assertEqual(al.agy_args([]), [b, *e])
        self.assertEqual(al.agy_args(["-c"]), [b, *e, "-c"])
        self.assertEqual(al.agy_args([b, "-c"]), [*e, b, "-c"])
        self.assertEqual(al.agy_args(["--effort", "max"]), [b, "--effort", "max"])
        self.assertEqual(al.agy_args(["--effort=low"]), [b, "--effort=low"])
        self.assertEqual(al.agy_args(["update"]), ["update"])

    def test_failed_ip_check_blocks_before_anything_is_touched(self):
        rc, call, cred = self._main(verify=1)
        self.assertEqual(rc, 1)
        call.assert_not_called()
        self.assertEqual(cred.rec["blob"], "DESKTOP")
        self.assertFalse((self.home / ".agy-profiles").exists())

    def test_other_agy_are_killed_after_the_countdown_then_agy_starts(self):
        rc, call, cred = self._main(others=["Antigravity.exe 20", "agy.exe 30"])
        self.assertEqual(rc, 0)
        self.killed.assert_called_once_with(["Antigravity.exe 20", "agy.exe 30"])
        call.assert_called_once()
        self.assertEqual(cred.rec["blob"], "DESKTOP")

    def test_ctrl_c_in_the_countdown_kills_nothing(self):
        rc, call, cred = self._main(others=["agy.exe 30"], wait=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual(rc, 1)
        self.killed.assert_not_called()
        call.assert_not_called()

    def test_not_killed_blocks(self):
        rc, call, _cred = self._main(others=["agy.exe 30"], left=["agy.exe 30"])
        self.assertEqual(rc, 1)
        call.assert_not_called()

    def test_countdown_ends_on_a_key_or_after_5_seconds(self):
        sleeps = []
        al.wait_key_or_timeout(5, kbhit=lambda: False, getch=None, sleep=sleeps.append)
        self.assertAlmostEqual(sum(sleeps), 5.0)
        keys = iter([False, False, True])
        sleeps.clear()
        al.wait_key_or_timeout(5, kbhit=lambda: next(keys), getch=lambda: "x", sleep=sleeps.append)
        self.assertEqual(len(sleeps), 2)

    def test_kill_others_uses_taskkill_tree_and_waits(self):
        run = mock.Mock()
        states = iter([["agy.exe 30"], []])
        left = al.kill_others(["Antigravity.exe 20", "agy.exe 30"], run=run, others=lambda: next(states),
                              sleep=lambda s: None)
        self.assertEqual(left, [])
        self.assertEqual([c[0][0] for c in run.call_args_list],
                         [["taskkill", "/PID", "20", "/T", "/F"], ["taskkill", "/PID", "30", "/T", "/F"]])

    def test_handback_waits_for_the_killed_launchers_end(self):
        al.write_state({"active": 6})
        n = []

        def sleep(_s):
            n.append(1)
            if len(n) == 3:
                al.write_state(None)                      # the other launcher's end() ran
        al.wait_session_handback(sleep=sleep)
        self.assertEqual(len(n), 3)

    def test_runs_agy_in_its_folder_and_gives_the_credential_back(self):
        rc, call, cred = self._main()
        self.assertEqual(rc, 0)
        args, kw = call.call_args
        self.assertEqual(args[0], [str(self.home / "agy.exe"), "--dangerously-skip-permissions", "--effort", "high"])
        self.assertEqual(kw["cwd"], str(self.home / "VCP" / "Agy-Profile-4"))
        self.assertEqual(kw["env"]["HTTPS_PROXY"], "http://127.0.0.1:1018")
        self.assertEqual(cred.rec["blob"], "DESKTOP")


class ModelAndTails(Base):
    def test_set_agy_flag(self):
        d = sp.empty()
        sp.create(d, pid=4)
        sp.set_agy(d, 4, True)
        self.assertTrue(sp.agy_enabled(sp.get(d, 4)))
        sp.set_agy(d, 4, False)
        self.assertFalse(sp.agy_enabled(sp.get(d, 4)))
        self.assertNotIn("agy", sp.get(d, 4))

    def test_agy_folders_are_tails_by_strict_number(self):
        for pid in (7, 17):
            sp.agy_home(pid).mkdir(parents=True)
            sp.agy_workdir(pid).mkdir(parents=True)
        with mock.patch.object(profile_tails, "_set_bats", return_value=[]):
            kinds = {(t["kind"], Path(t["path"]).name) for t in profile_tails.quick_scan(7)}
        self.assertEqual(kinds, {("agy_home", ".agy-7"), ("agy_workdir", "Agy-Profile-7")})


if __name__ == "__main__":
    unittest.main()
