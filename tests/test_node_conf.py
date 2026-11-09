"""Host IPC NODE_CONF <Proxy-n> (MODS_CONTRACT.md "Mod chains", Host): the proxy link of a node by its service name
for the chains mod; a QUIET command (the link holds secrets: never logged); a host command no mod can take over."""

import json
import logging
import socket
import threading
import unittest

import mod_host
from vless2socks import ipc_server
from vless2socks.ipc_server import SingleInstanceIpcServer, send_ipc_request
from tests.gui_base import _Base

WG = ("wireguard://aGVsbG9oZWxsb2hlbGxvaGVsbG9oZWxsb2hlbGxvMTI=:c2VydmVyc2VydmVyc2VydmVyc2VydmVyc2VydmVyMTI="
      "@203.0.113.7:51820?address=10.0.0.2/32#wg")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NodeConfGuiTest(_Base):
    def _command(self, name, *args):
        """_ipc_on_command as the IPC thread calls it, the GUI thread pumping."""
        box = {}
        worker = threading.Thread(target=lambda: box.setdefault("r", self.app._ipc_on_command(name, list(args))))
        worker.start()
        while worker.is_alive():
            while self.app.from_threads:
                func, fargs = self.app.from_threads.pop(0)
                func(*fargs)
            self.app.update()
            worker.join(0.01)
        return json.loads(box["r"])

    def test_link_by_service_name(self):
        wg = self.add_proxy(1310, "wg-NL-FREE-257", system=False)
        other = self.add_proxy(1311, "VLESS DE", system=False)
        wg.cfg.update(sid="Proxy-240", url=WG)
        other.cfg.update(sid="Proxy-241", url="")
        r = self._command("NODE_CONF", "Proxy-240")
        self.assertEqual(r, {"ok": True, "sid": "Proxy-240", "name": "wg-NL-FREE-257", "proto": "wireguard",
                             "url": WG})
        self.assertEqual(self._command("NODE_CONF", "Proxy-241")["proto"], "")
        self.assertEqual(self._command("NODE_CONF", "Proxy-999")["error"], "no such node")
        self.assertEqual(self._command("NODE_CONF")["error"], "bad arguments")
        self.assertEqual(self._command("NODE_CONF", "Proxy-240", "x")["error"], "bad arguments")
        other.cfg["sid"] = "Proxy-240"
        self.assertEqual(self._command("NODE_CONF", "Proxy-240")["error"], "sid is not unique")


class NodeConfServerTest(unittest.TestCase):
    def test_quiet_host_command(self):
        self.assertIn("NODE_CONF", ipc_server.COMMANDS_WITH_ARGS)
        self.assertIn("NODE_CONF", ipc_server.QUIET_COMMANDS)
        self.assertIn("NODE_CONF", mod_host.HOST_IPC_COMMANDS)
        port = _free_port()
        reply = json.dumps({"ok": True, "sid": "Proxy-240", "url": WG})
        server = SingleInstanceIpcServer(port=port, on_command=lambda name, args: reply)
        self.assertTrue(server.start())
        self.addCleanup(server.stop)
        with self.assertLogs(ipc_server.log, level=logging.DEBUG) as logs:
            ipc_server.log.info("marker")                   # assertLogs needs at least one record
            self.assertEqual(send_ipc_request("NODE_CONF Proxy-240", port=port), reply)
        text = "\n".join(logs.output)
        self.assertNotIn("NODE_CONF", text)
        self.assertNotIn("wireguard://", text)

    def test_a_mod_cannot_take_it_over(self):
        m = mod_host.ModManifest(id="evil", api=2, version="1", name={"en": "e"}, description={}, icon="",
                                 entry="main.py", control_port=None, autostart_setting=None, dir=None,
                                 ipc_commands=("NODE_CONF",))
        self.assertEqual(mod_host.relay_table([m]), {})


if __name__ == "__main__":
    unittest.main()
