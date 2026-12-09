"""Antigravity CLI (agy) of SystemProfile N (SYSTEM_PROFILE_SPEC.md 18.3): per-profile file token storage
(AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1), parallel multi-profile launches without killing other agy/desktop
instances, one-time migration from DPAPI slots / legacy state.json, IP check gating, dead marker pruning,
crash restarts, herdr workspace/tab routing, agy flag and tails .agy-N / Agy-Profile-N."""

import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "mods" / "profiles"
if str(MOD) not in sys.path:
    sys.path.append(str(MOD))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agy_herdr  # noqa: E402
import agy_launch as al  # noqa: E402
import profile_tails  # noqa: E402
import system_profiles as sp  # noqa: E402

# agy_launch puts MOD_DIR at sys.path[0] on import; keep ROOT ahead of MOD so host `main` is never shadowed
if str(ROOT) in sys.path:
    sys.path.remove(str(ROOT))
sys.path.insert(0, str(ROOT))


class FakeCred:
    def __init__(self, rec=None):
        self.rec = None if rec is None else dict(rec)
        self.reads = 0
        self.writes = 0
        self.deletes = 0

    def read(self):
        self.reads += 1
        return None if self.rec is None else dict(self.rec)

    def write(self, rec):
        self.writes += 1
        self.rec = dict(rec)

    def delete(self):
        self.deletes += 1
        self.rec = None


class FakeProc:
    def __init__(self, pid=4000, rc=0, on_wait=None):
        self.pid = pid
        self._rc = rc
        self._on_wait = on_wait

    def wait(self):
        if self._on_wait is not None:
            return self._on_wait()
        return self._rc


def token_bytes(email: str, access: str = "tok") -> bytes:
    return json.dumps({
        "auth_method": "oauth",
        "id_token_email": email,
        "token": {"access_token": access, "token_type": "Bearer"},
    }).encode("utf-8")


def rec_raw(blob_b64: str) -> dict:
    return {"user": "antigravity", "blob": blob_b64, "persist": 2, "comment": ""}


def token_rec(email: str, access: str = "tok") -> dict:
    return rec_raw(base64.b64encode(token_bytes(email, access)).decode("ascii"))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patches = [
            mock.patch.object(sp, "USER_HOME", self.home),
            mock.patch.object(sp, "CLI_WORKDIR_ROOT", self.home / "VCP"),
            mock.patch.object(sp, "GUI_VBS_DIR", self.home / "herdrCenter"),
            mock.patch.object(al, "STATE_DIR", self.home / ".agy-profiles"),
            mock.patch.object(al, "SKILLS_REPO", self.home / "no_skills_repo"),
            mock.patch.object(al, "protect", lambda b: b"P" + b[::-1]),
            mock.patch.object(al, "unprotect", lambda b: b[1:][::-1]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class RealUserHome(unittest.TestCase):
    def test_normal_userprofile_kept(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": r"C:\Users\Admin"}, clear=True):
            self.assertEqual(sp.real_user_home(), Path(r"C:\Users\Admin"))

    def test_agy_profile_userprofile_unwrapped_to_parent(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": r"C:\Users\Admin\.agy-1"}, clear=True):
            self.assertEqual(sp.real_user_home(), Path(r"C:\Users\Admin"))

    def test_agy_profile_case_insensitive_and_home_fallback(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": r"C:\Users\Admin\.AGY-12"}, clear=True):
            self.assertEqual(sp.real_user_home(), Path(r"C:\Users\Admin"))
        with mock.patch.dict(os.environ, {"HOME": r"C:\Users\Admin\.agy-5"}, clear=True):
            self.assertEqual(sp.real_user_home(), Path(r"C:\Users\Admin"))

    def test_non_profile_dotdir_is_not_stripped(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": r"C:\Users\Admin\.agy-profiles"}, clear=True):
            self.assertEqual(sp.real_user_home(), Path(r"C:\Users\Admin\.agy-profiles"))


class FileTokenMigration(Base):
    def test_slot_is_encrypted_on_disk(self):
        al.save_slot(4, token_rec("p4@example.com", "SECRET_TOKEN"))
        raw = (sp.agy_home(4) / al.SLOT_NAME).read_bytes()
        self.assertNotIn(b"SECRET_TOKEN", raw)
        self.assertNotIn(b"p4@example.com", raw)
        self.assertEqual(al.load_slot(4)["blob"], token_rec("p4@example.com", "SECRET_TOKEN")["blob"])

    def test_migrates_signin_bin_atomically_keeps_slot_and_is_idempotent(self):
        al.save_slot(4, token_rec("p4@example.com", "tok4"))
        with mock.patch.object(al, "Cred", side_effect=AssertionError("Cred must not be touched")), \
             mock.patch.object(al.os, "replace", wraps=os.replace) as rep:
            self.assertTrue(al.ensure_file_token(4))
            rep.assert_called_once()

        dst = al.token_path(4)
        self.assertTrue(dst.is_file())
        self.assertEqual(json.loads(dst.read_text(encoding="utf-8"))["id_token_email"], "p4@example.com")
        self.assertTrue((sp.agy_home(4) / al.SLOT_NAME).is_file())
        self.assertEqual(list(dst.parent.glob("*.tmp")), [])

        # Repeated call does not overwrite an updated token file and does not touch Cred
        updated = token_bytes("p4@example.com", "refreshed_tok4")
        dst.write_bytes(updated)
        with mock.patch.object(al, "Cred", side_effect=AssertionError("Cred must not be touched")):
            self.assertTrue(al.ensure_file_token(4))
        self.assertEqual(dst.read_bytes(), updated)

    def test_invalid_or_corrupt_signin_bin_does_not_crash(self):
        sp.agy_home(4).mkdir(parents=True, exist_ok=True)
        # 1. Non-JSON payload inside valid base64
        al.save_slot(4, rec_raw(base64.b64encode(b"{not json").decode("ascii")))
        with mock.patch.object(al, "Cred", side_effect=AssertionError("Cred must not be touched")):
            self.assertFalse(al.ensure_file_token(4))
        self.assertFalse(al.token_path(4).exists())

        # 2. JSON array instead of JSON object
        al.save_slot(4, rec_raw(base64.b64encode(b"[1, 2, 3]").decode("ascii")))
        with mock.patch.object(al, "Cred", side_effect=AssertionError("Cred must not be touched")):
            self.assertFalse(al.ensure_file_token(4))
        self.assertFalse(al.token_path(4).exists())

        # 3. Corrupted DPAPI / garbage bytes in vless2socks-signin.bin
        (sp.agy_home(4) / al.SLOT_NAME).write_bytes(b"corrupt-bytes")
        with mock.patch.object(al, "Cred", side_effect=AssertionError("Cred must not be touched")):
            self.assertFalse(al.ensure_file_token(4))
        self.assertFalse(al.token_path(4).exists())

    def test_without_state_json_cred_is_never_instantiated(self):
        cred_cls = mock.Mock(side_effect=AssertionError("Cred must not be called without state.json"))
        with mock.patch.object(al, "Cred", cred_cls):
            self.assertFalse(al.ensure_file_token(5))
        cred_cls.assert_not_called()

    def test_legacy_state_dead_holders_migrates_active_restores_desktop_and_cleans_state(self):
        desk = token_rec("desktop@example.com", "desk_tok")
        p4_old = token_rec("p4@example.com", "old_tok4")
        p4_fresh = token_rec("p4@example.com", "fresh_tok4")
        al.save_slot(None, desk)
        al.save_slot(4, p4_old)
        al.write_state({"active": 4, "holders": [{"pid": 99991, "created": 1}]})
        takeover = al.STATE_DIR / "takeover.json"
        takeover.write_text(json.dumps({"by": 5}), encoding="utf-8")
        cred = FakeCred(p4_fresh)

        self.assertTrue(al.ensure_file_token(4, cred=cred, alive=lambda _h: False))
        # Took fresh token from Cred rather than stale signin.bin
        self.assertEqual(
            json.loads(al.token_path(4).read_text(encoding="utf-8"))["token"]["access_token"],
            "fresh_tok4",
        )
        self.assertEqual(cred.rec["blob"], desk["blob"])
        self.assertFalse((al.STATE_DIR / "state.json").exists())
        self.assertFalse(takeover.exists())

    def test_legacy_state_dead_holders_also_migrates_prev_pid_when_other_profile_starts(self):
        desk = token_rec("desktop@example.com", "desk_tok")
        p4_fresh = token_rec("p4@example.com", "fresh_tok4")
        p5 = token_rec("p5@example.com", "tok5")
        al.save_slot(None, desk)
        al.save_slot(5, p5)
        al.write_state({"active": 4, "holders": [{"pid": 99991, "created": 1}]})
        takeover = al.STATE_DIR / "takeover.json"
        takeover.write_text("{}", encoding="utf-8")
        cred = FakeCred(p4_fresh)

        self.assertTrue(al.ensure_file_token(5, cred=cred, alive=lambda _h: False))
        self.assertEqual(
            json.loads(al.token_path(5).read_text(encoding="utf-8"))["token"]["access_token"],
            "tok5",
        )
        self.assertEqual(
            json.loads(al.token_path(4).read_text(encoding="utf-8"))["token"]["access_token"],
            "fresh_tok4",
        )
        self.assertEqual(cred.rec["blob"], desk["blob"])
        self.assertFalse((al.STATE_DIR / "state.json").exists())
        self.assertFalse(takeover.exists())

    def test_legacy_state_dead_holders_without_desktop_bin_deletes_cred(self):
        p4_fresh = token_rec("p4@example.com", "fresh_tok4")
        p5 = token_rec("p5@example.com", "tok5")
        al.save_slot(5, p5)
        al.write_state({"active": 4, "holders": [{"pid": 99991, "created": 1}]})
        cred = FakeCred(p4_fresh)

        self.assertTrue(al.ensure_file_token(5, cred=cred, alive=lambda _h: False))
        self.assertEqual(cred.deletes, 1)
        self.assertIsNone(cred.rec)
        self.assertEqual(
            json.loads(al.token_path(4).read_text(encoding="utf-8"))["token"]["access_token"],
            "fresh_tok4",
        )
        self.assertFalse((al.STATE_DIR / "state.json").exists())

    def test_legacy_state_live_holder_migrates_other_profile_without_touching_cred_or_state(self):
        p1_live = token_rec("p1@example.com", "live_tok1")
        p5 = token_rec("p5@example.com", "tok5")
        al.save_slot(5, p5)
        al.write_state({"active": 1, "holders": [{"pid": 12345, "created": 77}]})
        cred = FakeCred(p1_live)

        self.assertTrue(al.ensure_file_token(5, cred=cred, alive=lambda h: bool(h and h.get("pid") == 12345)))
        self.assertEqual(
            json.loads(al.token_path(5).read_text(encoding="utf-8"))["id_token_email"],
            "p5@example.com",
        )
        self.assertEqual((cred.reads, cred.writes, cred.deletes), (0, 0, 0))
        self.assertEqual(cred.rec["blob"], p1_live["blob"])
        self.assertTrue((al.STATE_DIR / "state.json").exists())
        self.assertEqual(al.read_state()["active"], 1)

    def test_desktop_bin_is_never_written_as_profile_token(self):
        desk = token_rec("desktop@example.com", "desk_tok")
        al.save_slot(None, desk)
        al.write_state({"active": 4, "holders": []})
        cred = FakeCred(desk)

        # Profile 4 has no signin.bin, Cred currently holds desktop.bin -> must NOT migrate desktop.bin
        self.assertFalse(al.ensure_file_token(4, cred=cred, alive=lambda _h: False))
        self.assertFalse(al.token_path(4).exists())
        self.assertEqual(cred.rec["blob"], desk["blob"])
        self.assertFalse((al.STATE_DIR / "state.json").exists())

        # Another profile triggering legacy cleanup while Cred holds desktop.bin also skips prev_pid
        al.save_slot(5, token_rec("p5@example.com", "tok5"))
        al.write_state({"active": 4, "holders": []})
        cred = FakeCred(desk)
        self.assertTrue(al.ensure_file_token(5, cred=cred, alive=lambda _h: False))
        self.assertFalse(al.token_path(4).exists())
        self.assertEqual(cred.rec["blob"], desk["blob"])


class Launcher(Base):
    def test_removed_legacy_single_instance_helpers_are_absent(self):
        for name in ("OTHERS", "running_others", "wait_key_or_timeout", "kill_others",
                     "wait_session_handback", "mark_takeover", "taken_over", "begin", "end"):
            self.assertFalse(hasattr(al, name), f"Legacy symbol {name} should be removed")

    def test_env_only_through_the_profiles_node_and_own_home(self):
        base = {
            "HTTPS_PROXY": "http://x:1",
            "CLAUDE_CONFIG_DIR": "c",
            "CLAUDE_SECURESTORAGE_CONFIG_DIR": "s",
            "PATH": "p",
        }
        env = al.agy_env(4, 1018, base=base)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            self.assertEqual(env[k], "http://127.0.0.1:1018")
        self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1")
        self.assertEqual(env["no_proxy"], "localhost,127.0.0.1")
        self.assertEqual(env["USERPROFILE"], str(self.home / ".agy-4"))
        self.assertEqual(env["HOME"], str(self.home / ".agy-4"))
        self.assertEqual(env["KEYBRIDGE_HOME"], str(self.home / "AppData" / "Roaming" / "keyBridge"))
        self.assertEqual(env["ANTIGRAVITY_REMOTE_OOB_AUTH"], "1")
        self.assertEqual(env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
        self.assertNotIn("CLAUDE_CONFIG_DIR", env)
        self.assertNotIn("CLAUDE_SECURESTORAGE_CONFIG_DIR", env)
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

    def _main(self, pid=4, extra=(), verify=0, port=1018, proc_rc=0, on_wait=None):
        exe = self.home / "agy.exe"
        exe.write_text("", encoding="utf-8")
        popen = mock.Mock(side_effect=lambda *a, **kw: FakeProc(pid=4000 + int(pid), rc=proc_rc, on_wait=on_wait))
        cred_cls = mock.Mock(side_effect=AssertionError("Cred must not be instantiated without state.json"))
        orig_run_agy = al.run_agy

        def _run_agy(*args, **kwargs):
            kwargs.setdefault("popen", popen)
            kwargs.setdefault("sleep", lambda _s: None)
            return orig_run_agy(*args, **kwargs)

        with mock.patch.object(al.sp, "port_of_profile", return_value=port), \
             mock.patch.object(al, "AGY_EXE", exe), \
             mock.patch.object(al, "verify_ip", return_value=verify), \
             mock.patch.object(al, "Cred", cred_cls), \
             mock.patch.object(al, "run_agy", side_effect=_run_agy), \
             mock.patch.object(al.os, "system"), \
             mock.patch("builtins.input", return_value=""):
            rc = al.main(["--profile", str(pid), *extra])
        return rc, popen, cred_cls

    def test_agy_always_starts_with_bypass_permissions(self):
        rc, popen, cred_cls = self._main()
        self.assertEqual(rc, 0)
        self.assertEqual(popen.call_args[0][0][1:], ["--dangerously-skip-permissions", "--effort", "high"])
        cred_cls.assert_not_called()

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
        rc, popen, cred_cls = self._main(pid=4, verify=1)
        self.assertEqual(rc, 1)
        popen.assert_not_called()
        cred_cls.assert_not_called()
        self.assertFalse(sp.agy_home(4).exists())
        self.assertFalse((sp.agy_home(4) / al.LOG_NAME).exists())
        self.assertFalse(al.STATE_DIR.exists())

    def test_runs_agy_in_its_folder_with_file_token_env(self):
        rc, popen, cred_cls = self._main(pid=4, port=1018)
        self.assertEqual(rc, 0)
        args, kw = popen.call_args
        self.assertEqual(args[0], [str(self.home / "agy.exe"), "--dangerously-skip-permissions", "--effort", "high"])
        self.assertEqual(kw["cwd"], str(self.home / "VCP" / "Agy-Profile-4"))
        self.assertEqual(kw["env"]["HTTPS_PROXY"], "http://127.0.0.1:1018")
        self.assertEqual(kw["env"]["USERPROFILE"], str(self.home / ".agy-4"))
        self.assertEqual(kw["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
        cred_cls.assert_not_called()

    def test_parallel_profiles_1_and_5_run_concurrently_and_isolated(self):
        al.save_slot(1, token_rec("p1@example.com", "tok1"))
        al.save_slot(5, token_rec("p5@example.com", "tok5"))
        exe = self.home / "agy.exe"
        exe.write_text("", encoding="utf-8")

        ports = {1: 1011, 5: 1015}
        barrier = threading.Barrier(2, timeout=5.0)
        seen: dict[int, dict] = {}
        seen_lock = threading.Lock()
        results: dict[int, int] = {}
        errors: list[BaseException] = []
        orig_run_agy = al.run_agy

        def fake_popen(cmd, cwd, env):
            home = Path(env["USERPROFILE"])
            pid = int(home.name.split("-")[1])
            with seen_lock:
                seen[pid] = {"cmd": cmd, "cwd": cwd, "env": dict(env)}

            def _wait():
                # Both profiles must be running at the exact same time (no blocking / killing)
                barrier.wait()
                return 0

            return FakeProc(pid=5000 + pid, rc=0, on_wait=_wait)

        def _run_agy(*args, **kwargs):
            kwargs.setdefault("popen", fake_popen)
            kwargs.setdefault("sleep", lambda _s: None)
            return orig_run_agy(*args, **kwargs)

        cred_cls = mock.Mock(side_effect=AssertionError("Cred must not be touched"))
        with mock.patch.object(al.sp, "port_of_profile", side_effect=lambda p: ports[int(p)]), \
             mock.patch.object(al, "AGY_EXE", exe), \
             mock.patch.object(al, "verify_ip", return_value=0), \
             mock.patch.object(al, "Cred", cred_cls), \
             mock.patch.object(al, "run_agy", side_effect=_run_agy), \
             mock.patch("builtins.input", return_value=""):
            def worker(p):
                try:
                    results[p] = al._main(p, [])
                except BaseException as e:
                    errors.append(e)

            t1 = threading.Thread(target=worker, args=(1,))
            t5 = threading.Thread(target=worker, args=(5,))
            t1.start()
            t5.start()
            t1.join(timeout=10)
            t5.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertEqual(results, {1: 0, 5: 0})
        cred_cls.assert_not_called()
        self.assertEqual(seen[1]["env"]["USERPROFILE"], str(self.home / ".agy-1"))
        self.assertEqual(seen[5]["env"]["USERPROFILE"], str(self.home / ".agy-5"))
        self.assertEqual(seen[1]["env"]["HTTPS_PROXY"], "http://127.0.0.1:1011")
        self.assertEqual(seen[5]["env"]["HTTPS_PROXY"], "http://127.0.0.1:1015")
        self.assertEqual(seen[1]["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
        self.assertEqual(seen[5]["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
        self.assertEqual(seen[1]["cwd"], str(self.home / "VCP" / "Agy-Profile-1"))
        self.assertEqual(seen[5]["cwd"], str(self.home / "VCP" / "Agy-Profile-5"))
        self.assertEqual(json.loads(al.token_path(1).read_text(encoding="utf-8"))["id_token_email"], "p1@example.com")
        self.assertEqual(json.loads(al.token_path(5).read_text(encoding="utf-8"))["id_token_email"], "p5@example.com")


class DeadMarkers(Base):
    def test_prune_dead_markers_removes_old_dead_keeps_live_and_fresh(self):
        al.STATE_DIR.mkdir(parents=True, exist_ok=True)
        now_ts = 1_000_000.0

        def mk(name: str, payload, age: float) -> Path:
            p = al.STATE_DIR / name
            if isinstance(payload, str):
                p.write_text(payload, encoding="utf-8")
            else:
                p.write_text(json.dumps(payload), encoding="utf-8")
            mtime = now_ts - age
            os.utime(p, (mtime, mtime))
            return p

        old_dead = mk("launcher_1_100.json", {"pid": 100, "created": 1}, age=60.0)
        old_legacy_dead = mk("launcher_1.json", {"pid": 101, "created": 1}, age=60.0)
        old_corrupt = mk("launcher_1_102.json", "{broken", age=60.0)
        old_live = mk("launcher_1_200.json", {"pid": 200, "created": 2}, age=60.0)
        fresh_dead = mk("launcher_1_300.json", {"pid": 300, "created": 3}, age=2.0)
        other_pid_dead = mk("launcher_10_400.json", {"pid": 400, "created": 4}, age=60.0)

        alive = lambda rec: bool(rec and rec.get("pid") == 200)
        removed = al.prune_dead_markers(pid=1, alive=alive, min_age_s=5.0, now=lambda: now_ts)
        self.assertEqual(removed, 3)
        self.assertFalse(old_dead.exists())
        self.assertFalse(old_legacy_dead.exists())
        self.assertFalse(old_corrupt.exists())
        self.assertTrue(old_live.exists())
        self.assertTrue(fresh_dead.exists())
        self.assertTrue(other_pid_dead.exists())

        # Global prune cleans profile 10's old dead marker as well
        removed_all = al.prune_dead_markers(alive=alive, min_age_s=5.0, now=lambda: now_ts)
        self.assertEqual(removed_all, 1)
        self.assertFalse(other_pid_dead.exists())
        self.assertTrue(old_live.exists())
        self.assertTrue(fresh_dead.exists())

    def test_launcher_running_detects_live_and_ignores_dead(self):
        al.STATE_DIR.mkdir(parents=True, exist_ok=True)
        (al.STATE_DIR / "launcher_2_111.json").write_text(json.dumps({"pid": 111, "created": 1}), encoding="utf-8")
        (al.STATE_DIR / "launcher_2_222.json").write_text(json.dumps({"pid": 222, "created": 2}), encoding="utf-8")
        self.assertTrue(al.launcher_running(2, alive=lambda r: bool(r and r.get("pid") == 222)))
        self.assertFalse(al.launcher_running(2, alive=lambda _r: False))


class RunAgyAndRestart(Base):
    def test_restart_verdict_rules(self):
        self.assertEqual(al.restart_verdict(0, 100.0, [], 110.0)[0], False)
        self.assertEqual(al.restart_verdict(1, 100.0, [], 110.0), (True, ""))
        self.assertEqual(al.restart_verdict(1, 100.0, [10.0, 20.0], 110.0), (True, ""))
        # RESTART_MAX crashes within window -> stop
        self.assertEqual(al.restart_verdict(1, 100.0, [10.0, 20.0, 30.0], 110.0)[0], False)
        # Old crashes outside RESTART_WINDOW_S no longer count
        self.assertEqual(al.restart_verdict(1, 1000.0, [10.0, 20.0, 30.0], 1000.0), (True, ""))

    def test_run_agy_normal_exit_does_not_restart(self):
        workdir = sp.agy_workdir(4)
        workdir.mkdir(parents=True)
        popen = mock.Mock(return_value=FakeProc(pid=101, rc=0))
        sleep = mock.Mock()
        rc = al.run_agy(4, 1018, [], workdir, popen=popen, sleep=sleep, now=lambda: 100.0, log=lambda *a: None)
        self.assertEqual(rc, 0)
        self.assertEqual(popen.call_count, 1)
        sleep.assert_not_called()

    def test_run_agy_restarts_up_to_limit_with_conversation_and_continue(self):
        workdir = sp.agy_workdir(4)
        workdir.mkdir(parents=True)
        conv_id = "12345678-1234-5678-1234-567812345678"
        guard = sp.agy_home(4) / ".gemini" / "config" / "usage-guard"
        guard.mkdir(parents=True)
        # First crash has a known conversation id via titlebar_<pid>.pid
        (guard / "titlebar_200.pid").write_text(json.dumps({"session": conv_id}), encoding="utf-8")

        pids = iter([200, 201, 202, 203])
        popen = mock.Mock(side_effect=lambda *a, **kw: FakeProc(pid=next(pids), rc=7))
        sleeps: list[float] = []
        t = [100.0]

        def clock():
            t[0] += 1.0
            return t[0]

        rc = al.run_agy(4, 1018, [], workdir, popen=popen, sleep=sleeps.append, now=clock, log=lambda *a: None)
        self.assertEqual(rc, 7)
        self.assertEqual(popen.call_count, 1 + al.RESTART_MAX)
        self.assertEqual(sleeps, [al.RESTART_PAUSE_S] * al.RESTART_MAX)
        # Every restart keeps --conversation <conv_id> without duplicating it
        for call in popen.call_args_list[1:]:
            cmd = call[0][0]
            self.assertEqual(cmd[-2:], ["--conversation", conv_id])
            self.assertEqual(cmd.count("--conversation"), 1)

        # Without known session id -> restarts with --continue
        popen2 = mock.Mock(side_effect=[FakeProc(pid=300, rc=2), FakeProc(pid=301, rc=0)])
        rc2 = al.run_agy(5, 1019, [], workdir, popen=popen2, sleep=lambda _s: None,
                         now=lambda: 500.0, log=lambda *a: None)
        self.assertEqual(rc2, 0)
        self.assertEqual(popen2.call_args_list[1][0][0][-1], "--continue")

    def test_run_agy_ctrl_c_during_pause_or_wait_cancels_restart(self):
        workdir = sp.agy_workdir(4)
        workdir.mkdir(parents=True)
        # Ctrl+C during restart pause
        popen = mock.Mock(return_value=FakeProc(pid=401, rc=3))
        rc = al.run_agy(4, 1018, [], workdir, popen=popen,
                        sleep=mock.Mock(side_effect=KeyboardInterrupt),
                        now=lambda: 100.0, log=lambda *a: None)
        self.assertEqual(rc, 3)
        self.assertEqual(popen.call_count, 1)

        # Ctrl+C during proc.wait()
        waits = iter([KeyboardInterrupt(), 130])

        def _wait():
            v = next(waits)
            if isinstance(v, BaseException):
                raise v
            return v

        popen2 = mock.Mock(return_value=FakeProc(pid=402, on_wait=_wait))
        sleep2 = mock.Mock()
        rc2 = al.run_agy(4, 1018, [], workdir, popen=popen2, sleep=sleep2,
                         now=lambda: 100.0, log=lambda *a: None)
        self.assertEqual(rc2, 130)
        self.assertEqual(popen2.call_count, 1)
        sleep2.assert_not_called()

    def test_run_agy_does_not_restart_subcommand_or_print_mode(self):
        workdir = sp.agy_workdir(4)
        workdir.mkdir(parents=True)
        for extra in (["update"], ["-p", "hello"], ["--print=hello"]):
            popen = mock.Mock(return_value=FakeProc(pid=501, rc=1))
            sleep = mock.Mock()
            rc = al.run_agy(4, 1018, extra, workdir, popen=popen, sleep=sleep,
                            now=lambda: 100.0, log=lambda *a: None)
            self.assertEqual(rc, 1)
            self.assertEqual(popen.call_count, 1)
            sleep.assert_not_called()


class FakeHerdrServer:
    """In-memory mock for agy_herdr.api_call supporting workspace/tab/pane operations."""

    def __init__(self):
        self.lock = threading.Lock()
        self.workspaces: dict[str, dict] = {}
        self.panes: dict[str, list[dict]] = {}
        self.runs: list[tuple[str, str]] = []
        self.calls: list[list[str]] = []
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def __call__(self, args: list[str], exe: str) -> dict:
        with self.lock:
            self.calls.append(list(args))
            if args == ["workspace", "list"]:
                return {"workspaces": [dict(w) for w in self.workspaces.values()]}
            if args[:2] == ["workspace", "create"]:
                label = args[args.index("--label") + 1]
                ws_id = self._next_id("ws")
                pane_id = self._next_id("pane")
                self.workspaces[ws_id] = {"workspace_id": ws_id, "label": label, "tab_count": 1}
                self.panes[ws_id] = [{"pane_id": pane_id}]
                return {"workspace": {"workspace_id": ws_id, "label": label}, "root_pane": {"pane_id": pane_id}}
            if args[:2] == ["pane", "list"]:
                ws_id = args[args.index("--workspace") + 1]
                return {"panes": list(self.panes[ws_id])}
            if args[:2] == ["tab", "create"]:
                ws_id = args[args.index("--workspace") + 1]
                tab_id = self._next_id("tab")
                pane_id = self._next_id("pane")
                self.workspaces[ws_id]["tab_count"] += 1
                self.panes[ws_id].append({"pane_id": pane_id})
                return {"tab": {"tab_id": tab_id}, "root_pane": {"pane_id": pane_id}}
            if args[:2] == ["pane", "run"]:
                self.runs.append((args[2], args[3]))
                return {}
            if args[:2] in (["workspace", "focus"], ["tab", "focus"]):
                return {}
            raise AssertionError(f"Unexpected herdr api args: {args}")


class HerdrRouting(Base):
    def _client_popen(self):
        # Use current process pid so real agy_herdr.process_marker / client_open sees a live process
        return mock.Mock(side_effect=lambda *a, **kw: FakeProc(pid=os.getpid()))

    def test_separate_workspaces_for_profiles_1_and_5(self):
        srv = FakeHerdrServer()
        popen = self._client_popen()
        r1 = agy_herdr.open_profile(1, ["py", "agy_launch.py", "--profile", "1"], "C:\\W1",
                                    al.STATE_DIR, False, exe="herdr.exe", api_call=srv,
                                    popen=popen, ensure=lambda _x: None, clock=lambda: 100.0)
        r5 = agy_herdr.open_profile(5, ["py", "agy_launch.py", "--profile", "5"], "C:\\W5",
                                    al.STATE_DIR, False, exe="herdr.exe", api_call=srv,
                                    popen=popen, ensure=lambda _x: None, clock=lambda: 101.0)
        self.assertEqual((r1, r5), ("started", "started"))
        labels = {w["label"] for w in srv.workspaces.values()}
        self.assertEqual(labels, {"agy-p1", "agy-p5"})
        self.assertEqual(len(srv.runs), 2)
        self.assertNotEqual(srv.runs[0][0], srv.runs[1][0])
        self.assertEqual(popen.call_count, 1)

    def test_second_chat_of_same_profile_opens_new_tab(self):
        srv = FakeHerdrServer()
        popen = self._client_popen()
        r1 = agy_herdr.open_profile(1, ["py", "agy_launch.py", "--profile", "1"], "C:\\W1",
                                    al.STATE_DIR, False, exe="herdr.exe", api_call=srv,
                                    popen=popen, ensure=lambda _x: None, clock=lambda: 100.0)
        r2 = agy_herdr.open_profile(1, ["py", "agy_launch.py", "--profile", "1"], "C:\\W1",
                                    al.STATE_DIR, True, exe="herdr.exe", api_call=srv,
                                    popen=popen, ensure=lambda _x: None, clock=lambda: 200.0)
        self.assertEqual((r1, r2), ("started", "new_chat"))
        self.assertEqual(len(srv.workspaces), 1)
        self.assertEqual(next(iter(srv.workspaces.values()))["tab_count"], 2)
        self.assertNotEqual(srv.runs[0][0], srv.runs[1][0])
        self.assertTrue(any(c[:2] == ["tab", "create"] and "agy 2" in c for c in srv.calls))
        self.assertTrue(any(c[:2] == ["tab", "focus"] for c in srv.calls))

    def test_double_click_within_busy_grace_uses_new_tab_and_expires_after_grace(self):
        srv = FakeHerdrServer()
        popen = self._client_popen()
        # First click at t=100.0 -> started in first_pane, recorded in herdr_agy_panes.json
        r1 = agy_herdr.open_profile(1, ["py", "agy_launch.py", "--profile", "1"], "C:\\W1",
                                    al.STATE_DIR, False, exe="herdr.exe", api_call=srv,
                                    popen=popen, ensure=lambda _x: None, clock=lambda: 100.0)
        self.assertEqual(r1, "started")
        panes_file = al.STATE_DIR / "herdr_agy_panes.json"
        self.assertTrue(panes_file.is_file())
        first_pane = srv.runs[0][0]
        self.assertIn(first_pane, json.loads(panes_file.read_text(encoding="utf-8")))

        # Rapid second click at t=102.0 (< BUSY_GRACE_S) before launcher marker appears -> new_chat
        r2 = agy_herdr.open_profile(1, ["py", "agy_launch.py", "--profile", "1"], "C:\\W1",
                                    al.STATE_DIR, False, exe="herdr.exe", api_call=srv,
                                    popen=popen, ensure=lambda _x: None, clock=lambda: 102.0)
        self.assertEqual(r2, "new_chat")
        self.assertNotEqual(srv.runs[1][0], first_pane)

        # After BUSY_GRACE_S has elapsed and launcher_running=False -> reuses first_pane ("started")
        r3 = agy_herdr.open_profile(1, ["py", "agy_launch.py", "--profile", "1"], "C:\\W1",
                                    al.STATE_DIR, False, exe="herdr.exe", api_call=srv,
                                    popen=popen, ensure=lambda _x: None,
                                    clock=lambda: 100.0 + agy_herdr.BUSY_GRACE_S + 1.0)
        self.assertEqual(r3, "started")
        self.assertEqual(srv.runs[2][0], first_pane)

    def test_parallel_open_profile_opens_only_one_client_window(self):
        srv = FakeHerdrServer()
        popen = self._client_popen()
        start_gate = threading.Barrier(2, timeout=5.0)
        results: dict[int, str] = {}
        errors: list[BaseException] = []

        def worker(pid: int):
            try:
                start_gate.wait()
                results[pid] = agy_herdr.open_profile(
                    pid, ["py", "agy_launch.py", "--profile", str(pid)], f"C:\\W{pid}",
                    al.STATE_DIR, False, exe="herdr.exe", api_call=srv,
                    popen=popen, ensure=lambda _x: None, clock=lambda: 100.0,
                )
            except BaseException as e:
                errors.append(e)

        t1 = threading.Thread(target=worker, args=(1,))
        t5 = threading.Thread(target=worker, args=(5,))
        t1.start()
        t5.start()
        t1.join(timeout=10)
        t5.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertEqual(results, {1: "started", 5: "started"})
        self.assertEqual({w["label"] for w in srv.workspaces.values()}, {"agy-p1", "agy-p5"})
        self.assertEqual(popen.call_count, 1)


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
