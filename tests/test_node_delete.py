"""Copies of AmneziaWG (MODS_CONTRACT.md "Mod chains", Host): NODE_LIST "key_hash" (a short sha256 of the WireGuard /
AmneziaWG private key, never the key) and host IPC NODE_DELETE <sid> [<sid> ...] (deletes like the UI, refuses unknown /
protected / reserved nodes, never deletes every proxy); HostAPI.node_delete of the mod "chains" with a fake send."""

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
CHAINS = ROOT / "mods" / "chains"
if str(CHAINS) not in sys.path:
    sys.path.insert(0, str(CHAINS))

import chains_host
import gui
import mod_host
from vless2socks import ipc_server
from tests import helpers
from tests.gui_base import _Base

K1 = "aGVsbG9oZWxsb2hlbGxvaGVsbG9oZWxsb2hlbGxvMTI="           # fake keys
K2 = "b3RoZXJvdGhlcm90aGVyb3RoZXJvdGhlcm90aGVyMTI="
PUB = "c2VydmVyc2VydmVyc2VydmVyc2VydmVyc2VydmVyMTI="
WG1 = f"wireguard://{K1}:{PUB}@203.0.113.7:51820?address=10.0.0.2/32#wg1"
WG1B = f"wireguard://{K1}:{PUB}@203.0.113.9:2408?address=10.0.0.3/32#wg1b"
AWG1 = f"amneziawg://{K1}:{PUB}@203.0.113.8:51820?address=10.0.0.2/32&jc=4#awg"
WG2 = f"wireguard://{K2}:{PUB}@203.0.113.7:51820?address=10.0.0.2/32#wg2"
VLESS = "vless://00000000-0000-0000-0000-000000000000@192.0.2.3:443?security=none#v"


class KeyHashTest(unittest.TestCase):
    def setUp(self):
        gui._KEY_HASH_CACHE.clear()

    def test_same_key_same_hash(self):
        h = gui._node_key_hash(WG1)
        self.assertRegex(h, r"^[0-9a-f]{12}$")
        self.assertEqual(gui._node_key_hash(WG1B), h)               # other server, same key
        self.assertEqual(gui._node_key_hash(AWG1), h)               # AmneziaWG with the same key
        self.assertNotEqual(gui._node_key_hash(WG2), h)
        self.assertNotIn(h, K1)

    def test_other_proxies_and_garbage(self):
        for url in (VLESS, "socks5://127.0.0.1:1080", "", None, "nonsense://x", "wireguard://"):
            self.assertEqual(gui._node_key_hash(url), "", url)

    def test_cached_per_url(self):
        gui._node_key_hash(WG1)
        with mock.patch("vless2socks.url.parse_proxy_url", side_effect=AssertionError("parsed again")):
            self.assertRegex(gui._node_key_hash(WG1), r"^[0-9a-f]{12}$")


class RegistrationTest(unittest.TestCase):
    def test_host_command(self):
        self.assertIn("NODE_DELETE", ipc_server.COMMANDS_WITH_ARGS)
        self.assertIn("NODE_DELETE", mod_host.HOST_IPC_COMMANDS)
        m = mod_host.ModManifest(id="evil", api=2, version="1", name={"en": "e"}, description={}, icon="",
                                 entry="main.py", control_port=None, autostart_setting=None, dir=None,
                                 ipc_commands=("NODE_DELETE",))
        self.assertEqual(mod_host.relay_table([m]), {})


class NodeDeleteGuiTest(_Base):
    def setUp(self):
        super().setUp()
        gui._KEY_HASH_CACHE.clear()
        p = mock.patch.object(gui.ProxyInstance, "destroy")     # no process stop / config unlink in tests
        self.destroy = p.start()
        self.addCleanup(p.stop)
        self.a = self.add_proxy(1310, "wg-a", system=False)
        self.b = self.add_proxy(1311, "wg-b", system=False)
        self.c = self.add_proxy(1312, "vless-c", system=False)
        self.a.cfg.update(sid="Proxy-240", url=WG1)
        self.b.cfg.update(sid="Proxy-241", url=WG1B)
        self.c.cfg.update(sid="Proxy-242", url=VLESS)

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

    def _sids(self):
        return [i.cfg["sid"] for i in self.app.instances]

    def test_node_list_key_hash(self):
        nodes = {n["sid"]: n for n in self.node_list()}
        self.assertEqual(nodes["Proxy-240"]["key_hash"], nodes["Proxy-241"]["key_hash"])
        self.assertRegex(nodes["Proxy-240"]["key_hash"], r"^[0-9a-f]{12}$")
        self.assertEqual(nodes["Proxy-242"]["key_hash"], "")
        self.assertNotIn(K1, json.dumps(list(nodes.values())))

    def test_deletes_and_refuses_unknown(self):
        saved = self.app.saved
        r = self._command("NODE_DELETE", "Proxy-241", "Proxy-999", "Proxy-241")
        self.assertEqual(r, {"ok": True, "deleted": ["Proxy-241"],
                             "refused": [{"sid": "Proxy-999", "reason": "no such node"}]})
        self.assertEqual(self._sids(), ["Proxy-240", "Proxy-242"])
        self.assertGreater(self.app.saved, saved)                   # instances.json written
        for _ in range(100):                                        # processes are stopped in the background
            if self.destroy.called:
                break
            threading.Event().wait(0.02)
        self.assertEqual(self.destroy.call_count, 1)

    def test_refuses_protected_and_reserved(self):
        helpers.tag_node(self.app, 1310, protected="Узел закреплён")
        self.b.cfg["chain_reserve"] = {"chain": "chain-3", "name": "discord.fast"}
        r = self._command("NODE_DELETE", "Proxy-240", "Proxy-241")
        self.assertTrue(r["ok"])
        self.assertEqual(r["deleted"], [])
        self.assertEqual(r["refused"][0], {"sid": "Proxy-240", "reason": "Узел закреплён"})
        self.assertEqual(r["refused"][1]["sid"], "Proxy-241")
        self.assertIn("discord.fast", r["refused"][1]["reason"])
        self.assertEqual(len(self.app.instances), 3)

    def test_never_deletes_every_proxy(self):
        r = self._command("NODE_DELETE", "Proxy-240", "Proxy-241", "Proxy-242")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "cannot delete the last proxy")
        self.assertEqual(len(self.app.instances), 3)
        self.destroy.assert_not_called()

    def test_bad_arguments(self):
        self.assertEqual(self._command("NODE_DELETE"), {"ok": False, "error": "bad arguments"})
        self.assertEqual(self._command("NODE_DELETE", ""), {"ok": False, "error": "bad arguments"})
        self.assertEqual(len(self.app.instances), 3)


class HostApiNodeDeleteTest(unittest.TestCase):
    def test_sends_one_line_with_a_long_timeout(self):
        sent = []
        reply = {"ok": True, "deleted": ["Proxy-1"], "refused": [{"sid": "Proxy-2", "reason": "no such node"}]}

        def send(line, timeout):
            sent.append((line, timeout))
            return json.dumps(reply)
        api = chains_host.HostAPI(send=send)
        self.assertEqual(api.node_delete(["Proxy-1", " Proxy-2 "]), reply)
        self.assertEqual(sent, [("NODE_DELETE Proxy-1 Proxy-2", 30.0)])

    def test_validation_and_old_host(self):
        sent = []
        api = chains_host.HostAPI(send=lambda line, timeout: sent.append(line) or "UNKNOWN")
        for bad in ([], None, [""], ["Proxy 1"], ["Proxy-1", "a\tb"]):
            self.assertEqual(api.node_delete(bad), {"ok": False, "error": "bad sid"}, bad)
        self.assertEqual(sent, [])
        self.assertIsNone(api.node_delete(["Proxy-1"]))             # older host: UNKNOWN
        self.assertIsNone(chains_host.HostAPI(send=lambda line, timeout: None).node_delete(["Proxy-1"]))


if __name__ == "__main__":
    unittest.main()
