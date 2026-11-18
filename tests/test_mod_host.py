"""Mods host (mod_host.py, MODS_CONTRACT.md): manifests, discovery, enable switch, launch command,
code stamp, opening a mod through its control port, and running a mod in process (frozen --mod <id>).

Everything runs in temp folders: the real mods/ folder and settings.json are never touched, and no
socket ever goes to the app's ports 10198/10199 (the user's app is running) - a real control server
here listens on a free ephemeral port only.
"""

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import mod_host

REAL_APP_DIR = Path(__file__).resolve().parent.parent


def _manifest(mod_id="demo", **over):
    data = {"id": mod_id, "api": 1, "version": "1.2.3",
            "name": {"ru": "Демо", "en": "Demo"},
            "description": {"ru": "Описание", "en": "Description"},
            "icon": "🧩", "entry": "main.py"}
    data.update(over)
    return data


class _TempMods(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_mods_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mods = self.tmp / "mods"
        self.mods.mkdir()

    def make_mod(self, folder="demo", data=None, raw=None, main="print('hi')\n"):
        d = self.mods / folder
        d.mkdir(parents=True, exist_ok=True)
        text = raw if raw is not None else json.dumps(_manifest(folder) if data is None else data,
                                                      ensure_ascii=False)
        (d / "manifest.json").write_text(text, encoding="utf-8")
        if main is not None:
            (d / "main.py").write_text(main, encoding="utf-8")
        return d


class ManifestTest(_TempMods):
    def test_valid_manifest_loads_all_fields(self):
        d = self.make_mod(data=_manifest(control_port=40123, autostart_setting="demo_autostart"))
        m = mod_host.load_manifest(d)
        self.assertEqual(m.id, "demo")
        self.assertEqual(m.api, 1)
        self.assertEqual(m.version, "1.2.3")
        self.assertEqual(m.icon, "🧩")
        self.assertEqual(m.entry, "main.py")
        self.assertEqual(m.control_port, 40123)
        self.assertEqual(m.autostart_setting, "demo_autostart")
        self.assertEqual(Path(m.dir).resolve(), d.resolve())
        self.assertEqual(Path(m.entry_path()).resolve(), (d / "main.py").resolve())

    def test_optional_fields_default_to_none(self):
        m = mod_host.load_manifest(self.make_mod())
        self.assertIsNone(m.control_port)
        self.assertIsNone(m.autostart_setting)

    def test_manifest_is_frozen(self):
        m = mod_host.load_manifest(self.make_mod())
        with self.assertRaises(Exception):
            m.id = "other"

    def test_bad_json_raises_mod_error(self):
        d = self.make_mod(raw="{not json")
        with self.assertRaises(mod_host.ModError):
            mod_host.load_manifest(d)

    def test_missing_manifest_raises_mod_error(self):
        d = self.mods / "empty"
        d.mkdir()
        with self.assertRaises(mod_host.ModError):
            mod_host.load_manifest(d)

    def test_missing_required_fields_raise(self):
        for field in ("id", "entry", "name"):
            data = _manifest()
            del data[field]
            d = self.make_mod(data=data)
            with self.subTest(field=field), self.assertRaises(mod_host.ModError):
                mod_host.load_manifest(d)

    def test_id_must_equal_folder_name(self):
        d = self.make_mod(folder="demo", data=_manifest("other"))
        with self.assertRaises(mod_host.ModError):
            mod_host.load_manifest(d)

    def test_api_too_new_is_rejected(self):
        d = self.make_mod(data=_manifest(api=mod_host.MOD_API_VERSION + 1))
        with self.assertRaises(mod_host.ModError):
            mod_host.load_manifest(d)

    def test_mod_error_is_value_error(self):
        self.assertTrue(issubclass(mod_host.ModError, ValueError))

    def test_constants(self):
        self.assertEqual(mod_host.MOD_API_VERSION, 2)
        self.assertEqual(mod_host.MODS_DIR_NAME, "mods")
        self.assertEqual(mod_host.DISABLED_KEY, "mods_disabled")

    def test_title_language_fallback(self):
        m = mod_host.load_manifest(self.make_mod())
        self.assertEqual(m.title("ru"), "Демо")
        self.assertEqual(m.title("en"), "Demo")
        self.assertEqual(m.title("de"), "Demo")                      # unknown lang -> en
        only_ru = mod_host.load_manifest(self.make_mod("ruonly", _manifest("ruonly", name={"ru": "Только"})))
        self.assertEqual(only_ru.title("de"), "Только")              # no en -> ru
        empty = mod_host.load_manifest(self.make_mod("noname", _manifest("noname", name={"de": "X"})))
        self.assertEqual(empty.title("fr"), "noname")                # nothing -> id

    def test_real_profiles_manifest_loads(self):
        d = REAL_APP_DIR / "mods" / "profiles"
        if not (d / "manifest.json").is_file():
            self.skipTest("mods/profiles/manifest.json not present yet")
        m = mod_host.load_manifest(d)                                # read only
        self.assertEqual(m.id, "profiles")
        self.assertLessEqual(m.api, mod_host.MOD_API_VERSION)
        self.assertTrue(Path(m.entry_path()).is_file())


class DiscoverTest(_TempMods):
    def test_sorted_by_id_and_broken_skipped_with_log(self):
        self.make_mod("zeta")
        self.make_mod("alpha")
        self.make_mod("broken", raw="{oops")
        self.make_mod("mismatch", data=_manifest("notmismatch"))
        (self.mods / "not_a_mod").mkdir()                            # no manifest at all
        (self.mods / "stray.txt").write_text("x", encoding="utf-8")  # a file, not a folder
        logged = []
        found = mod_host.discover(self.mods, log=logged.append)
        self.assertEqual([m.id for m in found], ["alpha", "zeta"])
        joined = "\n".join(map(str, logged))
        self.assertIn("broken", joined)
        self.assertIn("mismatch", joined)

    def test_missing_mods_dir_is_empty(self):
        self.assertEqual(mod_host.discover(self.tmp / "nope", log=lambda msg: None), [])

    def test_no_log_does_not_crash(self):
        self.make_mod("broken", raw="{oops")
        self.assertEqual(mod_host.discover(self.mods), [])


class EnabledTest(_TempMods):
    def test_is_enabled_reads_disabled_list(self):
        m = mod_host.load_manifest(self.make_mod())
        asked = []

        def getter(disabled):
            def get(key, default=None):
                asked.append(key)
                return disabled if key == mod_host.DISABLED_KEY else default
            return get

        self.assertTrue(mod_host.is_enabled(m, settings_get=getter([])))
        self.assertTrue(mod_host.is_enabled(m, settings_get=getter(None)))
        self.assertTrue(mod_host.is_enabled(m, settings_get=getter(["other"])))
        self.assertFalse(mod_host.is_enabled(m, settings_get=getter(["demo"])))
        self.assertIn(mod_host.DISABLED_KEY, asked)


class LaunchCommandTest(_TempMods):
    def setUp(self):
        super().setUp()
        self.m = mod_host.load_manifest(self.make_mod())
        self.app = self.tmp / "app"
        self.app.mkdir()
        p = mock.patch.object(mod_host, "APP_DIR", self.app, create=True)
        p.start()
        self.addCleanup(p.stop)

    def test_frozen(self):
        cmd = mod_host.launch_command(self.m, frozen=True, executable=r"C:\App\vless2socks.exe")
        self.assertEqual(cmd, [r"C:\App\vless2socks.exe", "--mod", "demo"])

    def test_dev_without_venv_uses_pythonw_next_to_python(self):
        cmd = mod_host.launch_command(self.m, frozen=False, executable=r"C:\Py\python.exe")
        self.assertEqual(len(cmd), 2)
        self.assertEqual(os.path.normcase(cmd[0]), os.path.normcase(r"C:\Py\pythonw.exe"))
        self.assertEqual(Path(cmd[1]).resolve(), Path(self.m.entry_path()).resolve())

    def test_dev_prefers_app_venv_pythonw(self):
        venv = self.app / ".venv" / "Scripts"
        venv.mkdir(parents=True)
        (venv / "pythonw.exe").write_bytes(b"")
        cmd = mod_host.launch_command(self.m, frozen=False, executable=r"C:\Py\python.exe")
        self.assertEqual(Path(cmd[0]).resolve(), (venv / "pythonw.exe").resolve())
        self.assertEqual(Path(cmd[1]).resolve(), Path(self.m.entry_path()).resolve())


class CodeStampTest(_TempMods):
    def test_newest_py_mtime_as_int_string(self):
        d = self.make_mod()
        (d / "helper.py").write_text("x = 1\n", encoding="utf-8")
        (d / "notes.txt").write_text("not code\n", encoding="utf-8")
        os.utime(d / "main.py", (1_700_000_000, 1_700_000_000.7))
        os.utime(d / "helper.py", (1_700_000_500, 1_700_000_500.9))
        os.utime(d / "notes.txt", (1_800_000_000, 1_800_000_000))   # newer, but not *.py
        m = mod_host.load_manifest(d)
        self.assertEqual(mod_host.code_stamp(m), "1700000500")

    def test_error_gives_zero(self):
        m = mod_host.load_manifest(self.make_mod())
        shutil.rmtree(m.dir)
        self.assertEqual(mod_host.code_stamp(m), "0")


class _ControlServer:
    """A mod's control port on a free ephemeral port: one line in, one line out."""

    def __init__(self, replies):
        self.replies = replies
        self.received = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        assert self.port not in (10198, 10199)
        self.sock.listen(5)
        self.sock.settimeout(5)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                data = b""
                try:
                    while not data.endswith(b"\n"):
                        chunk = conn.recv(1024)
                        if not chunk:
                            break
                        data += chunk
                except OSError:
                    pass
                cmd = data.decode("utf-8", "replace").strip()
                self.received.append(cmd)
                reply = self.replies.get(cmd, "ERR")
                try:
                    conn.sendall((reply + "\n").encode("utf-8"))
                except OSError:
                    pass

    def close(self):
        self.sock.close()


class SendControlTest(_TempMods):
    def test_real_server_round_trip(self):
        srv = _ControlServer({"PING": "OK", "VERSION": "123"})
        self.addCleanup(srv.close)
        m = mod_host.load_manifest(self.make_mod(data=_manifest(control_port=srv.port)))
        self.assertEqual(mod_host.send_control(m, "PING"), "OK")
        self.assertEqual(mod_host.send_control(m, "VERSION"), "123")
        self.assertEqual(srv.received[:2], ["PING", "VERSION"])

    def test_unreachable_is_none(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()                                                    # nobody listens there now
        m = mod_host.load_manifest(self.make_mod(data=_manifest(control_port=port)))
        self.assertIsNone(mod_host.send_control(m, "PING", timeout=0.5))

    def test_no_control_port_is_none(self):
        m = mod_host.load_manifest(self.make_mod())
        self.assertIsNone(mod_host.send_control(m, "PING"))


class ManifestV2Test(_TempMods):
    """api 2 fields (MODS_STAGE4_PLAN.md 5.0); an api-1 manifest without them still loads."""

    def test_defaults_for_api_1(self):
        m = mod_host.load_manifest(self.make_mod())
        self.assertEqual((m.service, m.backup_files, m.ipc_commands), (False, (), ()))

    def test_fields_load(self):
        m = mod_host.load_manifest(self.make_mod(data=_manifest(
            api=2, service=True, backup_files=["a.json", "logs/b.log"], ipc_commands=["DO_IT", "GET_2"])))
        self.assertTrue(m.service)
        self.assertEqual(m.backup_files, ("a.json", "logs/b.log"))
        self.assertEqual(m.ipc_commands, ("DO_IT", "GET_2"))

    def test_bad_fields_invalidate_the_manifest(self):
        for over in ({"service": "yes"}, {"backup_files": "a.json"}, {"backup_files": ["../a"]},
                     {"backup_files": ["a/../b"]}, {"backup_files": ["C:/a"]}, {"backup_files": ["/a"]},
                     {"backup_files": ["a\\b"]}, {"ipc_commands": ["lower"]}, {"ipc_commands": "X"}):
            with self.subTest(over=over), self.assertRaises(mod_host.ModError):
                mod_host.load_manifest(self.make_mod(data=_manifest(api=2, **over)))

    def two_mods(self):
        a = mod_host.load_manifest(self.make_mod("aaa", data=_manifest(
            "aaa", backup_files=["z.json", "same.json"], ipc_commands=["X_CMD", "SHOW", "NODE_LIST"])))
        b = mod_host.load_manifest(self.make_mod("bbb", data=_manifest(
            "bbb", backup_files=["same.json", "b.json"], ipc_commands=["X_CMD", "Y_CMD"])))
        return [b, a]

    def test_backup_files_union_sorted(self):
        self.assertEqual(mod_host.backup_files(self.two_mods()), ["b.json", "same.json", "z.json"])

    def test_relay_table_first_by_id_wins_and_host_names_are_ignored(self):
        said = []
        table = mod_host.relay_table(self.two_mods(), log=said.append)
        self.assertEqual({k: v.id for k, v in table.items()}, {"X_CMD": "aaa", "Y_CMD": "bbb"})
        self.assertEqual(len(said), 3)                     # SHOW, NODE_LIST, the clash

    def test_runtime_dir_under_the_root(self):
        self.assertEqual(mod_host.runtime_dir("x"), mod_host.runtime_root() / "x")


class LaunchExtraTest(_TempMods):
    def test_extra_is_appended(self):
        m = mod_host.load_manifest(self.make_mod())
        self.assertEqual(mod_host.launch_command(m, frozen=True, executable="v.exe", extra=["--background"]),
                         ["v.exe", "--mod", "demo", "--background"])
        self.assertEqual(mod_host.launch_command(m, frozen=False, extra=["--background"])[-2:],
                         [str(m.entry_path()), "--background"])


class EnsureRunningTest(_TempMods):
    def setUp(self):
        super().setUp()
        self.m = mod_host.load_manifest(self.make_mod(data=_manifest(control_port=40999)))
        self.popen = mock.MagicMock()

    def test_running_is_not_started(self):
        with mock.patch.object(mod_host, "send_control", return_value="OK"):
            self.assertTrue(mod_host.ensure_running(self.m, popen=self.popen, wait=lambda s: None))
        self.popen.assert_not_called()

    def test_started_in_the_background_then_answers(self):
        replies = iter([None, None, "OK"])
        with mock.patch.object(mod_host, "send_control", lambda *a, **k: next(replies)):
            self.assertTrue(mod_host.ensure_running(self.m, popen=self.popen, wait=lambda s: None))
        self.assertEqual(self.popen.call_args[0][0][-1], "--background")

    def test_gives_up_after_the_timeout(self):
        waits = []
        with mock.patch.object(mod_host, "send_control", return_value=None):
            self.assertFalse(mod_host.ensure_running(self.m, popen=self.popen, wait=waits.append, timeout=1.0))
        self.assertEqual(len(waits), 4)

    def test_no_control_port(self):
        m = mod_host.load_manifest(self.make_mod("noport"))
        self.assertFalse(mod_host.ensure_running(m, popen=self.popen))
        self.popen.assert_not_called()


class RequestControlTest(_TempMods):
    def serve(self, reply: bytes):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        got = {}

        def run():
            conn, _ = srv.accept()
            with conn:
                got["line"] = conn.recv(65536)
                conn.sendall(reply)
        threading.Thread(target=run, daemon=True).start()
        return srv.getsockname()[1], got

    def test_long_reply_is_read_whole(self):
        body = "x" * 300000
        port, got = self.serve(body.encode() + b"\n")
        m = mod_host.load_manifest(self.make_mod(data=_manifest(control_port=port)))
        self.assertEqual(mod_host.request_control(m, "IPC GET_IT", timeout=5), body)
        self.assertEqual(got["line"], b"IPC GET_IT\n")

    def test_nothing_listening_is_none(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        m = mod_host.load_manifest(self.make_mod(data=_manifest(control_port=port)))
        self.assertIsNone(mod_host.request_control(m, "IPC X", timeout=1))


class OpenModTest(_TempMods):
    """send_control is replaced by a scripted fake: no sockets at all."""

    def setUp(self):
        super().setUp()
        self.m = mod_host.load_manifest(self.make_mod(data=_manifest(control_port=40999)))
        self.stamp = mod_host.code_stamp(self.m)
        self.sent = []
        self.running = True
        self.quit_reply = "OK"
        self.version = self.stamp
        self.popen = mock.MagicMock()

        def fake_send(m, cmd, timeout=1.0):
            self.sent.append(cmd)
            if not self.running:
                return None
            if cmd == "PING":
                return "OK"
            if cmd == "VERSION":
                return self.version
            if cmd == "SHOW":
                return "OK"
            if cmd == "QUIT":
                if self.quit_reply == "OK":
                    self.running = False                             # the mod exits
                return self.quit_reply
            return "ERR"

        p = mock.patch.object(mod_host, "send_control", side_effect=fake_send)
        p.start()
        self.addCleanup(p.stop)

    def open(self):
        return mod_host.open_mod(self.m, popen=self.popen, wait=lambda s: None)

    def assert_started(self):
        self.popen.assert_called_once()
        args, kwargs = self.popen.call_args
        self.assertEqual(args[0] if args else kwargs.get("args"), mod_host.launch_command(self.m))
        self.assertEqual(Path(kwargs["cwd"]).resolve(), Path(mod_host.APP_DIR).resolve())

    def test_running_same_stamp_is_shown(self):
        self.assertEqual(self.open(), "shown")
        self.assertIn("SHOW", self.sent)
        self.assertNotIn("QUIT", self.sent)
        self.popen.assert_not_called()

    def test_running_old_stamp_is_restarted(self):
        self.version = "1"
        self.assertEqual(self.open(), "restarted (newer code)")
        self.assertIn("QUIT", self.sent)
        self.assertNotIn("SHOW", self.sent)
        self.assert_started()

    def test_quit_refused_shows_old_version(self):
        self.version = "1"
        self.quit_reply = "ERR"
        self.assertEqual(self.open(), "shown (old version)")
        self.assertLess(self.sent.index("QUIT"), self.sent.index("SHOW"))
        self.popen.assert_not_called()

    def test_not_running_is_started(self):
        self.running = False
        self.assertEqual(self.open(), "started")
        self.assert_started()

    # ── a mod that carries traffic (13.11.2026: opening "Цепочки" rebuilt all 8 working chains) ──
    def traffic_mod(self):
        return mod_host.load_manifest(self.make_mod("trafficmod", data=_manifest(
            "trafficmod", control_port=40998, service=True, carries_traffic=True)))

    def test_traffic_mod_with_old_code_is_only_shown(self):
        m = self.traffic_mod()
        self.version = "1"
        self.assertTrue(m.carries_traffic)
        self.assertEqual(mod_host.open_mod(m, popen=self.popen, wait=lambda s: None), mod_host.UPDATE_PENDING)
        self.assertIn("SHOW", self.sent)
        self.assertNotIn("QUIT", self.sent)
        self.popen.assert_not_called()

    def test_traffic_mod_not_running_is_started(self):
        m = self.traffic_mod()
        self.running = False
        self.assertEqual(mod_host.open_mod(m, popen=self.popen, wait=lambda s: None), "started")
        self.popen.assert_called_once()

    def test_carries_traffic_is_a_bool(self):
        with self.assertRaises(mod_host.ModError):
            mod_host.load_manifest(self.make_mod("bad", data=_manifest("bad", carries_traffic="yes")))
        self.assertFalse(self.m.carries_traffic)                     # default: off

    def test_restart_cli_restarts_with_background(self):
        m = self.traffic_mod()
        self.version = "1"
        adopted = []
        with mock.patch.object(mod_host, "discover", return_value=[m]), \
                mock.patch.object(mod_host, "adopt_running",
                                  side_effect=lambda mm: adopted.append(list(self.sent))):
            self.assertEqual(mod_host.restart_cli(["--mod-restart", "trafficmod", "--background"],
                                                  popen=self.popen, wait=lambda s: None), 0)
        self.assertIn("QUIT", self.sent)
        self.assertEqual(len(adopted), 1)                            # the lock names the old copy before QUIT
        self.assertNotIn("QUIT", adopted[0])
        args, _kw = self.popen.call_args
        self.assertEqual(args[0], mod_host.launch_command(m, extra=["--background"]))

    def test_restart_cli_unknown_mod(self):
        with mock.patch.object(mod_host, "discover", return_value=[]):
            self.assertEqual(mod_host.restart_cli(["--mod-restart", "nope"], popen=self.popen), 2)
        self.assertEqual(mod_host.restart_cli(["--mod-restart"], popen=self.popen), 2)
        self.popen.assert_not_called()

    def test_restart_command(self):
        self.assertEqual(mod_host.restart_command("chains", True, frozen=True, executable="v.exe"),
                         ["v.exe", "--mod-restart", "chains", "--background"])
        dev = mod_host.restart_command("apps", frozen=False)
        self.assertEqual(dev[-2:], ["--mod-restart", "apps"])
        self.assertTrue(dev[-3].endswith("mod_host.py"))

    def test_no_control_port_is_started(self):
        m = mod_host.load_manifest(self.make_mod("plain"))
        self.assertEqual(mod_host.open_mod(m, popen=self.popen, wait=lambda s: None), "started")
        self.popen.assert_called_once()
        args, kwargs = self.popen.call_args
        self.assertEqual(args[0] if args else kwargs.get("args"), mod_host.launch_command(m))


class RunInProcessTest(_TempMods):
    def test_runs_entry_as_main_with_mod_dir_on_path(self):
        marker = self.tmp / "marker.txt"
        main = ("import sys, helper\n"
                "if __name__ == '__main__':\n"
                f"    with open({str(marker)!r}, 'w', encoding='utf-8') as f:\n"
                "        f.write(helper.VALUE)\n")
        d = self.make_mod("runme", main=main)
        (d / "helper.py").write_text("VALUE = 'ran'\n", encoding="utf-8")
        saved_path, saved_argv = list(sys.path), list(sys.argv)
        self.addCleanup(lambda: (sys.path.__setitem__(slice(None), saved_path),
                                 sys.argv.__setitem__(slice(None), saved_argv),
                                 sys.modules.pop("helper", None)))
        rc = mod_host.run_mod_in_process("runme", mods_dir=self.mods)
        self.assertEqual(rc, 0)
        self.assertEqual(marker.read_text(encoding="utf-8"), "ran")

    def _argv_mod(self):
        marker = self.tmp / "argv.json"
        main = ("import json, sys\n"
                f"with open({str(marker)!r}, 'w', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv[1:]))\n")
        self.make_mod("argvmod", main=main)
        saved_path, saved_argv = list(sys.path), list(sys.argv)
        self.addCleanup(lambda: (sys.path.__setitem__(slice(None), saved_path),
                                 sys.argv.__setitem__(slice(None), saved_argv)))
        return marker

    def test_rest_of_argv_reaches_the_mod(self):
        marker = self._argv_mod()
        self.assertEqual(mod_host.run_mod_in_process("argvmod", mods_dir=self.mods, rest=["--background"]), 0)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), ["--background"])

    def test_rest_defaults_to_what_follows_mod_id_in_sys_argv(self):
        marker = self._argv_mod()
        sys.argv = ["v.exe", "--mod", "argvmod", "--background", "x"]
        self.assertEqual(mod_host.run_mod_in_process("argvmod", mods_dir=self.mods), 0)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), ["--background", "x"])


class ServiceWatchTest(unittest.TestCase):
    """mod_host.ServiceWatch (16.11.2026): enabled service mods are kept up while the host runs and QUIT on
    its exit; PING / QUIT / starts are recorders, no socket and no process."""

    def setUp(self):
        mk = lambda mod_id, **kw: mod_host.ModManifest(
            id=mod_id, api=2, version="1", name={"en": mod_id}, description={}, icon="", entry="main.py",
            control_port=kw.pop("port", 40990), autostart_setting=kw.pop("auto", None), dir=Path("."), **kw)
        self.svc = mk("svc", service=True, auto="svc_auto")         # autostart setting does not matter
        self.off = mk("off", service=True)
        self.plain = mk("plain")                                    # not a service: no --background start
        self.noport = mk("noport", service=True, port=None)
        self.alive = {}
        self.sent, self.started = [], []
        self.now = [0.0]
        self.ok_start = True
        settings = self.settings = {mod_host.DISABLED_KEY: ["off"]}
        self.watch = mod_host.ServiceWatch(
            [self.svc, self.off, self.plain, self.noport], ensure=self.ensure, send=self.send,
            settings_get=lambda k, d=None: settings.get(k, d), clock=lambda: self.now[0])

    def send(self, m, cmd, timeout=1.0):
        self.sent.append((m.id, cmd))
        return "OK" if self.alive.get(m.id) else None

    def ensure(self, m):
        self.started.append(m.id)
        self.alive[m.id] = self.ok_start
        return self.ok_start

    def test_kept_are_enabled_services_with_a_port(self):
        self.assertEqual([m.id for m in mod_host.kept_services(self.watch.mods, self.watch.settings_get)], ["svc"])

    def test_alive_mod_is_left_alone(self):
        self.alive["svc"] = True
        self.assertEqual(self.watch.check(), [])
        self.assertEqual(self.sent, [("svc", "PING")])

    def test_started_after_the_misses_in_a_row(self):
        for _ in range(mod_host.WATCH_MISSES - 1):
            self.assertEqual(self.watch.check(), [])
        self.assertEqual(self.watch.check(), ["svc"])
        self.assertEqual(self.started, ["svc"])

    def test_a_failed_start_backs_off(self):
        self.ok_start = False
        for _ in range(mod_host.WATCH_MISSES):
            self.watch.check()
        self.assertEqual(self.started, ["svc"])
        for _ in range(5):                                  # inside the back-off: no new start
            self.watch.check()
        self.assertEqual(self.started, ["svc"])
        self.now[0] = mod_host.WATCH_BACKOFF_S[0] + 1
        self.watch.check()
        self.assertEqual(self.started, ["svc", "svc"])
        self.now[0] += mod_host.WATCH_BACKOFF_S[0] + 1      # the second back-off is longer
        self.watch.check()
        self.assertEqual(len(self.started), 2)

    def test_answer_resets_the_misses(self):
        self.watch.check()
        self.alive["svc"] = True
        self.watch.check()
        self.alive["svc"] = False
        self.watch.check()
        self.assertEqual(self.started, [])

    def test_stop_all_quits_and_ends_the_watch(self):
        self.alive["svc"] = True
        self.assertEqual(self.watch.stop_all(), ["svc"])
        self.assertEqual(self.sent, [("svc", "QUIT")])
        self.alive["svc"] = False
        for _ in range(mod_host.WATCH_MISSES + 1):
            self.watch.check()
        self.assertEqual(self.started, [])

    # settings mods_watchdog (Моды -> ⚙ "Автозапуск остановленных модов (watcher)", 16.11.2026)
    def test_watchdog_on_by_default(self):
        self.assertTrue(mod_host.watchdog_on(lambda k, d=None: d))
        self.assertTrue(mod_host.watchdog_on(lambda k, d=None: None))       # junk -> on
        self.assertFalse(mod_host.watchdog_on(lambda k, d=None: False))

        def boom(k, d=None):
            raise OSError("settings.json")
        self.assertTrue(mod_host.watchdog_on(boom))

    def test_watchdog_off_no_ping_no_start(self):
        self.settings[mod_host.WATCHDOG_KEY] = False
        for _ in range(mod_host.WATCH_MISSES + 3):
            self.assertEqual(self.watch.check(), [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.started, [])

    def test_watchdog_read_live_each_round(self):
        self.watch.check()                                  # one miss while on
        self.settings[mod_host.WATCHDOG_KEY] = False
        self.watch.check()
        self.assertEqual(self.started, [])
        self.settings[mod_host.WATCHDOG_KEY] = True         # back on: the first round starts at once
        self.assertEqual(self.watch.check(), ["svc"])
        self.assertEqual(self.started, ["svc"])

    def test_watchdog_back_on_ignores_the_backoff(self):
        self.ok_start = False
        for _ in range(mod_host.WATCH_MISSES):
            self.watch.check()
        self.assertEqual(self.started, ["svc"])             # failed: backing off now
        self.settings[mod_host.WATCHDOG_KEY] = False
        self.watch.check()
        self.settings[mod_host.WATCHDOG_KEY] = True
        self.watch.check()
        self.assertEqual(self.started, ["svc", "svc"])

    def test_watchdog_back_on_leaves_alive_mods_alone(self):
        self.alive["svc"] = True
        self.settings[mod_host.WATCHDOG_KEY] = False
        self.watch.check()
        self.settings[mod_host.WATCHDOG_KEY] = True
        self.assertEqual(self.watch.check(), [])
        self.assertEqual(self.started, [])

    def test_kick_starts_now_and_only_when_on(self):
        self.assertEqual(self.watch.kick(), ["svc"])        # no WATCH_MISSES wait
        self.alive["svc"] = False
        self.settings[mod_host.WATCHDOG_KEY] = False
        self.assertEqual(self.watch.kick(), [])
        self.settings[mod_host.WATCHDOG_KEY] = True
        self.watch.stop_all()
        self.assertEqual(self.watch.kick(), [])             # host exiting: no starts
        self.assertEqual(self.started, ["svc"])

    def test_run_stops_on_the_event(self):
        stop = threading.Event()
        calls = []
        self.watch.check = lambda: (calls.append(1), stop.set())
        self.watch.run(stop, interval=0.01)
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main()
