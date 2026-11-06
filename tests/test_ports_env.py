"""Ports from the environment (MODS_CONTRACT.md, Ports): V2S_IPC_PORT, V2S_MOD_PORT_<ID>. A bad value must never fall
back to the running app's ports; the test run itself sits on private ports."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mod_host
import profiles_console as pc
import tests
from vless2socks import ipc_server
from vless2socks.ipc_server import env_port, mod_port_var

ROOT = Path(__file__).resolve().parent.parent


def _python(code, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("V2S_")}
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**clean, **env}, text=True,
                          capture_output=True, timeout=60)


class EnvPort(unittest.TestCase):
    def test_default_value_and_blank(self):
        with mock.patch.dict(os.environ, {"X_PORT": "4242"}):
            self.assertEqual(env_port("X_PORT", 1), 4242)
        with mock.patch.dict(os.environ, {"X_PORT": "  "}):
            self.assertEqual(env_port("X_PORT", 1), 1)
        self.assertEqual(env_port("X_PORT_NOT_SET", 1), 1)
        self.assertIsNone(env_port("X_PORT_NOT_SET", None))

    def test_bad_value_is_an_error_not_the_default(self):
        for bad in ("abc", "0", "65536", "-1", "1.5"):
            with self.subTest(bad), mock.patch.dict(os.environ, {"X_PORT": bad}), self.assertRaises(ValueError):
                env_port("X_PORT", 10199)

    def test_variable_of_a_mod(self):
        self.assertEqual(mod_port_var("profiles"), "V2S_MOD_PORT_PROFILES")
        self.assertEqual(mod_port_var("my-mod_2"), "V2S_MOD_PORT_MY_MOD_2")


class Process(unittest.TestCase):
    CODE = "from vless2socks import ipc_server as i; print(i.DEFAULT_IPC_PORT, i.send_ipc_request.__defaults__[0])"

    def test_default_port_without_the_variable(self):
        self.assertEqual(_python(self.CODE).stdout.split(), ["10199", "10199"])

    def test_the_variable_reaches_every_default(self):
        self.assertEqual(_python(self.CODE, V2S_IPC_PORT="41999").stdout.split(), ["41999", "41999"])

    def test_bad_variable_stops_the_start(self):
        run = _python(self.CODE, V2S_IPC_PORT="1O199")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("V2S_IPC_PORT", run.stderr)


class Manifest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "demo"
        self.dir.mkdir()
        (self.dir / "main.py").write_text("")
        (self.dir / "manifest.json").write_text(json.dumps(
            {"id": "demo", "api": 2, "version": "1", "name": {"en": "D"}, "entry": "main.py", "control_port": 40123}))

    def test_manifest_port_and_override(self):
        self.assertEqual(mod_host.load_manifest(self.dir).control_port, 40123)
        with mock.patch.dict(os.environ, {"V2S_MOD_PORT_DEMO": "40124"}):
            self.assertEqual(mod_host.load_manifest(self.dir).control_port, 40124)

    def test_bad_override_makes_the_manifest_invalid(self):
        with mock.patch.dict(os.environ, {"V2S_MOD_PORT_DEMO": "x"}), self.assertRaises(mod_host.ModError):
            mod_host.load_manifest(self.dir)


class TestRun(unittest.TestCase):
    def test_this_run_is_not_on_the_ports_of_the_running_app(self):
        self.assertNotIn(ipc_server.DEFAULT_IPC_PORT, tests.REAL_PORTS)
        self.assertNotIn(pc.CONSOLE_PORT, tests.REAL_PORTS)
        self.assertNotIn(mod_host.find("profiles").control_port, tests.REAL_PORTS)
        self.assertEqual(mod_host.find("profiles").control_port, pc.CONSOLE_PORT)
