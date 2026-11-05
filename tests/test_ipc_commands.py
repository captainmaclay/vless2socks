"""The IPC line protocol of the host (vless2socks/ipc_server.py): commands with arguments reach on_command as sent,
long replies are read whole, a command nobody handles gets an answer; on a free port, never 10199."""

import json
import socket
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import gui
from vless2socks.ipc_server import SingleInstanceIpcServer, send_ipc_command, send_ipc_request


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server(unittest.TestCase):
    def test_arguments_keep_their_case_and_long_reply_is_read_whole(self):
        calls = []
        big = json.dumps({"ok": True, "pad": "x" * 5000})

        def on_command(name, args):
            calls.append((name, args))
            return big

        port = _free_port()
        server = SingleInstanceIpcServer(port=port, on_command=on_command)
        self.assertTrue(server.start())
        self.addCleanup(server.stop)
        self.assertEqual(send_ipc_request("node_set_on_bridge Proxy-5 1", port=port), big)
        self.assertEqual(calls, [("NODE_SET_ON_BRIDGE", ["Proxy-5", "1"])])
        self.assertEqual(send_ipc_command("PING", port=port), "PONG")
        self.assertEqual(send_ipc_command("SHOW", port=port), "OK")

    def test_without_handler_the_reply_says_so(self):
        port = _free_port()
        server = SingleInstanceIpcServer(port=port)
        server.start()
        self.addCleanup(server.stop)
        self.assertFalse(json.loads(send_ipc_request("NODE_SET_ON_BRIDGE Proxy-5 1", port=port))["ok"])

    def test_relayed_command_without_a_mod_is_unknown(self):
        port = _free_port()
        server = SingleInstanceIpcServer(port=port)
        server.start()
        self.addCleanup(server.stop)
        self.assertEqual(send_ipc_request("GET_SYSTEM_PROFILES", port=port), "UNKNOWN")

    def test_restart_reaches_the_running_proxies_only(self):
        class App:                                      # the real methods, no Tk: after() runs at once
            _ipc_on_restart = gui.VlessApp._ipc_on_restart
            restart_all = gui.VlessApp.restart_all
            _log = staticmethod(lambda msg: None)

            def after(self, ms, fn):
                fn()
                called.set()

        called = threading.Event()
        app = App()
        up = SimpleNamespace(running=True, is_transitioning=False)
        app.instances = [up, SimpleNamespace(running=False, is_transitioning=False),
                         SimpleNamespace(running=True, is_transitioning=True)]
        app.restart_proxies_throttled = mock.Mock()
        port = _free_port()
        server = SingleInstanceIpcServer(port=port, on_restart=app._ipc_on_restart)
        self.assertTrue(server.start())
        self.addCleanup(server.stop)
        self.assertEqual(send_ipc_command("RESTART", port=port), "OK")
        self.assertTrue(called.wait(5))
        app.restart_proxies_throttled.assert_called_once_with([up])

    def test_restart_with_nothing_running_restarts_nothing(self):
        app = mock.Mock(instances=[SimpleNamespace(running=False, is_transitioning=False)])
        gui.VlessApp.restart_all(app)
        app.restart_proxies_throttled.assert_not_called()

    def test_no_instance(self):
        self.assertIsNone(send_ipc_request("NODE_LIST", port=_free_port(), timeout=1))


if __name__ == "__main__":
    unittest.main()
