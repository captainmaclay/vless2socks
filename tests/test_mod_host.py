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
        self.assertEqual(mod_host.MOD_API_VERSION, 1)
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


if __name__ == "__main__":
    unittest.main()
