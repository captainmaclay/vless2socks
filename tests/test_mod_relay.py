"""Host IPC relay and node API (MODS_STAGE4_PLAN.md 5.0) in a real sandboxed VlessApp and a real IPC server - on
free test ports only, a fake mod control server stands in for the mod. Ports 10198/10199 are never touched.

Covers the risk 5.E.2: a mod that calls NODE_LIST back while its relayed request is being answered must not
deadlock (the relay runs on an IPC thread, the GUI thread stays free)."""

import json
import socket
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import tests  # noqa: F401  - temp data files
import mod_host
from tests.ui_sandbox import Sandbox
from vless2socks import ipc_server


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class FakeMod:
    """Control port of a mod: one thread per connection, like the real one; ``handler(line) -> reply``."""

    def __init__(self, handler):
        self.handler = handler
        self.lines: list = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        with conn:
            buf = b""
            while b"\n" not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            line = buf.split(b"\n", 1)[0].decode("utf-8")
            self.lines.append(line)
            conn.sendall(f"{self.handler(line)}\n".encode("utf-8"))

    def close(self):
        self.sock.close()


def _manifest(port, commands=("GET_THING", "SLOW_THING", "SHOW"), mod_id="demo"):
    return mod_host.ModManifest(id=mod_id, api=2, version="1", name={"en": mod_id}, description={}, icon="x",
                                entry="main.py", control_port=port, autostart_setting=None, dir=Path("."),
                                ipc_commands=tuple(commands))


class RelayUnit(unittest.TestCase):
    """_ipc_on_other alone: no Tk."""

    def on_other(self, table, name, line):
        import gui
        return gui.VlessApp._ipc_on_other(SimpleNamespace(_relay_table=lambda: table), name, line)

    def test_raw_line_is_relayed_and_the_reply_comes_back(self):
        mod = FakeMod(lambda line: '{"ok": true, "x": "ответ"}')
        self.addCleanup(mod.close)
        m = _manifest(mod.port)
        reply = self.on_other({"GET_THING": m}, "GET_THING", "get_thing Case Sensitive")
        self.assertEqual(json.loads(reply)["x"], "ответ")
        self.assertEqual(mod.lines, ["IPC get_thing Case Sensitive"])

    def test_unlisted_name_is_none(self):
        self.assertIsNone(self.on_other({}, "NOPE", "NOPE"))

    def test_mod_down_is_none_and_nothing_is_started(self):
        m = _manifest(_free_port())
        import gui
        with mock.patch.object(gui.mod_host, "ensure_running") as ensure:
            self.assertIsNone(self.on_other({"GET_THING": m}, "GET_THING", "GET_THING"))
        ensure.assert_not_called()


class ServerOnOther(unittest.TestCase):
    """ipc_server: unknown commands go to on_other; None -> UNKNOWN; host names never reach it."""

    def setUp(self):
        self.port = _free_port()
        self.seen = []

        def other(name, line):
            self.seen.append((name, line))
            return '{"ok": true}' if name == "KNOWN" else None
        self.server = ipc_server.SingleInstanceIpcServer(port=self.port, on_other=other)
        self.assertTrue(self.server.start())
        self.addCleanup(self.server.stop)

    def ask(self, line):
        return ipc_server.send_ipc_request(line, port=self.port, timeout=5)

    def test_reply_of_on_other(self):
        self.assertEqual(self.ask("known with Args"), '{"ok": true}')
        self.assertEqual(self.seen, [("KNOWN", "known with Args")])

    def test_none_is_unknown(self):
        self.assertEqual(self.ask("SP_PIN 1 2"), "UNKNOWN")

    def test_host_commands_are_not_relayed(self):
        self.assertEqual(self.ask("PING"), "PONG")
        self.assertEqual(self.seen, [])

    def test_sp_commands_are_no_host_commands_any_more(self):
        for name in ("GET_SYSTEM_PROFILES", "SP_SET_EMAIL", "SP_PIN", "SP_UNPIN", "SP_DELETE"):
            self.assertNotIn(name, ipc_server.COMMANDS_WITH_ARGS)

    def test_slow_reply_outlives_the_read_timeout(self):
        release = threading.Event()

        def slow(name, line):
            release.wait(5)
            return '{"ok": "late"}'
        self.server.on_other = slow
        with mock.patch.object(ipc_server, "READ_TIMEOUT_S", 0.05):
            threading.Timer(0.3, release.set).start()
            self.assertEqual(self.ask("SLOW"), '{"ok": "late"}')


class HostApi(unittest.TestCase):
    """The whole path in a sandboxed app: IPC server on a free port, the GUI thread pumped by the test."""

    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox(language="ru", count=3, settings={"profiles_console_autostart": False})
        cls.app = cls.sb.app
        cls.app.attributes("-alpha", 0.0)
        cls.app.geometry("1100x800-3000-3000")           # off-screen, never over the user's windows
        cls.sb.settle()
        cls.port = _free_port()
        cls.server = ipc_server.SingleInstanceIpcServer(
            port=cls.port, on_command=cls.app._ipc_on_command, on_other=cls.app._ipc_on_other)
        assert cls.server.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.sb.close()

    def ask(self, line, timeout=20.0):
        """Client on a thread, the test thread pumps Tk (the GUI thread must stay free to answer)."""
        box = {}

        def run():
            box["reply"] = ipc_server.send_ipc_request(line, port=self.port, timeout=timeout)
        th = threading.Thread(target=run, daemon=True)
        th.start()
        deadline = time.time() + timeout
        while th.is_alive() and time.time() < deadline:
            self.app.update()
            time.sleep(0.005)
        self.assertFalse(th.is_alive(), f"no reply to {line}")
        return box["reply"]

    def test_node_list_shape(self):
        reply = json.loads(self.ask("NODE_LIST"))
        self.assertTrue(reply["ok"])
        self.assertEqual([n["port"] for n in reply["nodes"]], [self.app._inst_port(i) for i in self.app.instances])
        node = next(n for n in reply["nodes"] if n["port"] == 31080)
        for key in ("sid", "port", "listen", "name", "order", "running", "healthy", "transitioning", "system_proxy",
                    "work_proxy", "telegram_proxy", "on_bridge", "ip", "country", "flag", "ip_shown", "ip_at",
                    "ip_confirmed", "bridge_node"):
            self.assertIn(key, node)
        self.assertTrue(node["system_proxy"])
        self.assertEqual(node["listen"], "127.0.0.1:31080")

    def test_node_errors(self):
        self.assertEqual(json.loads(self.ask("NODE_CHECK_IP 1"))["error"], "no such node")
        self.assertEqual(json.loads(self.ask("NODE_CHECK_IP 31080"))["error"], "node stopped")
        self.assertEqual(json.loads(self.ask("NODE_SHOW 1"))["error"], "no such node")
        self.assertEqual(json.loads(self.ask("NODE_CHECK_IP abc"))["error"], "bad arguments")
        self.assertEqual(json.loads(self.ask("NODE_CHECK_IP 31080 nonsense"))["error"], "bad arguments")
        self.assertEqual(json.loads(self.ask("NODE_SET_ON_BRIDGE Proxy-1 2"))["error"], "bad arguments")
        self.assertEqual(json.loads(self.ask("SERVICES_RESTART nothing"))["error"], "bad arguments")

    def test_node_show(self):
        with mock.patch.object(self.app, "_do_show") as show, mock.patch.object(self.app, "_jump_to_instance") as jump:
            self.assertEqual(json.loads(self.ask("NODE_SHOW 31081")), {"ok": True})
        show.assert_called_once()
        jump.assert_called_once_with(self.app.instances.index(self.app._node_by_port(31081)))

    def test_node_bridge_setup(self):
        with mock.patch.object(self.app, "_do_show"), mock.patch.object(self.app, "open_bridge_setup") as opened:
            self.assertEqual(json.loads(self.ask("NODE_BRIDGE_SETUP 31081")), {"ok": True})
        self.assertIs(opened.call_args[0][0], self.app._node_by_port(31081))

    def test_node_start_of_a_stopped_node(self):
        self.sb.start_attempts.clear()
        reply = json.loads(self.ask("NODE_START 31082"))
        self.assertEqual(reply, {"ok": True, "running": False})
        self.assertEqual(self.sb.start_attempts[-1][0], "start_async")

    def test_gui_busy(self):
        with mock.patch.object(type(self.app), "IPC_GUI_WAIT_S", 0.05):
            with mock.patch.object(self.app, "after", lambda *a, **k: None):       # the GUI thread never runs it
                reply = json.loads(self.app._ipc_on_command("NODE_LIST", []))
        self.assertEqual(reply, {"ok": False, "error": "gui busy"})

    def test_services_restart_runs_once_at_a_time(self):
        with mock.patch.object(self.app, "execute_restart_services") as run:
            self.assertEqual(json.loads(self.ask("SERVICES_RESTART wsl")), {"ok": True, "started": True})
            run.assert_called_once_with(only="wsl")
            self.app._restart_services_busy = True
            self.addCleanup(setattr, self.app, "_restart_services_busy", False)
            self.assertEqual(json.loads(self.ask("SERVICES_RESTART work"))["error"], "restart in progress")
            run.assert_called_once()

    def test_mod_calling_node_list_during_a_relay_does_not_deadlock(self):
        host_port = self.port

        def handler(line):
            nodes = json.loads(ipc_server.send_ipc_request("NODE_LIST", port=host_port, timeout=10))["nodes"]
            return json.dumps({"ok": True, "nodes_seen": len(nodes)})
        mod = FakeMod(handler)
        self.addCleanup(mod.close)
        m = _manifest(mod.port)
        with mock.patch.object(self.app, "_relay_table", lambda: {"GET_THING": m}):
            reply = json.loads(self.ask("GET_THING"))
        self.assertEqual(reply, {"ok": True, "nodes_seen": len(self.app.instances)})

    def test_relay_keeps_the_gui_thread_free(self):
        release = threading.Event()

        def handler(line):
            release.wait(5)
            return '{"ok": true}'
        mod = FakeMod(handler)
        self.addCleanup(mod.close)
        self.addCleanup(release.set)
        m = _manifest(mod.port)
        with mock.patch.object(self.app, "_relay_table", lambda: {"SLOW_THING": m}):
            box = {}
            th = threading.Thread(target=lambda: box.update(r=ipc_server.send_ipc_request(
                "SLOW_THING", port=self.port, timeout=10)), daemon=True)
            th.start()
            started = time.monotonic()
            for _ in range(10):
                self.app.update()                      # Tk keeps running while the relay waits
                time.sleep(0.01)
            self.assertLess(time.monotonic() - started, 2)
            self.assertTrue(th.is_alive())
            release.set()
            th.join(5)
        self.assertEqual(box["r"], '{"ok": true}')

    def test_relay_table_of_the_app_ignores_host_names(self):
        self.app._mod_relay = None
        self.addCleanup(setattr, self.app, "_mod_relay", None)
        with mock.patch.dict(self.app.__dict__, {"_all_mods": [_manifest(1)]}):
            table = self.app._relay_table()
        self.assertEqual(sorted(table), ["GET_THING", "SLOW_THING"])


if __name__ == "__main__":
    unittest.main()
