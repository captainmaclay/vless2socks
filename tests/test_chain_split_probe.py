"""chain_runtime: the probe of a chain whose last hop is a split-tunnel WireGuard node (17.11.2026, chain-24
"On-Bridge · WorkProxy" / chain-25 "Ktalk · WorkProxy" through Proxy-7 :1030). Such a node lets only its AllowedIPs
into the tunnel, the internet probe hosts leave it by its fallback (System Proxy :1015) - the probe asks the node's
own subnets (from the node's xray config) instead."""

import json
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from vless2socks import chain_runtime as cr

PRIV = "aGVsbG9oZWxsb2hlbGxvaGVsbG9oZWxsb2hlbGxvMTI="
PUB = "c2VydmVyc2VydmVyc2VydmVyc2VydmVyc2VydmVyMTI="
VLESS = "vless://11111111-2222-3333-4444-555555555555@ger2.example:443?type=ws&security=tls&sni=ger2.example#v"
SERVER = ("203.0.113.50", 51820)

# private test addresses + one public (never asked)
ROUTES = ["10.20.0.0/16", "1.2.3.4/32", "10.20.30.40/32", "172.16.5.9/32", "fe80::/64", "192.168.77.0/24"]


def node_config(routes, proto="wireguard"):
    """A node's xray config as xray.runner writes it (secrets are fakes)."""
    return {"inbounds": [{"tag": "socks-in", "port": 1}],
            "outbounds": [{"tag": "proxy", "protocol": proto,
                           "settings": {"secretKey": "x", "peers": [{"publicKey": "y", "endpoint": "h:1",
                                                                     "allowedIPs": list(routes)}]}},
                          {"tag": "fallback", "protocol": "socks",
                           "settings": {"servers": [{"address": "127.0.0.1", "port": 1015}]}}]}


class SplitSocks5:
    """A local SOCKS5 server: CONNECT to an address of `answer` ({(host, port)}) gets bytes back, any other target is
    held silent (a dead tunnel / a closed port send nothing). Records the targets."""

    def __init__(self, answer=()):
        self.answer = set(answer)
        self.targets = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(50)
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
            try:
                conn.recv(3)
                conn.sendall(b"\x05\x00")
                head = conn.recv(4)
                if head[3] == 1:
                    host = socket.inet_ntoa(conn.recv(4))
                else:
                    host = conn.recv(conn.recv(1)[0]).decode()
                port = struct.unpack("!H", conn.recv(2))[0]
                self.targets.append((host, port))
                conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                conn.recv(4096)
                if (host, port) in self.answer:
                    conn.sendall(b"SSH-2.0-test\r\n")
                    conn.recv(10)
                else:
                    time.sleep(5)                       # silent until the probe gives up
            except OSError:
                pass

    def close(self):
        self.sock.close()


class SplitTargetsTest(unittest.TestCase):
    def test_private_hosts_first_then_subnets_public_and_v6_skipped(self):
        self.assertEqual(cr.split_targets(ROUTES), ["10.20.30.40", "172.16.5.9", "10.20.0.1", "192.168.77.1"])

    def test_capped(self):
        many = [f"10.0.0.{k}/32" for k in range(1, 40)]
        self.assertEqual(len(cr.split_targets(many)), cr.SPLIT_MAX_HOSTS)
        self.assertEqual(cr.split_targets(["bad", "", "0.0.0.0/0"]), [])

    def test_split_routes(self):
        self.assertEqual(cr._split_routes(node_config(ROUTES)), ROUTES)
        self.assertIsNone(cr._split_routes(node_config(["0.0.0.0/0", "::/0"])))      # a full tunnel
        self.assertIsNone(cr._split_routes(node_config(ROUTES, proto="vless")))        # not WireGuard
        self.assertIsNone(cr._split_routes({}))


class NodeConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        saved = list(cr._runtime_dirs)
        self.addCleanup(lambda: cr._runtime_dirs.__setitem__(slice(None), saved))
        cr._note_runtime_dir(self.tmp / "mods" / "chains")       # as ChainProcess(runtime_dir) does

    def write(self, port, cfg):
        (self.tmp / f"xray-config-{port}.json").write_text(json.dumps(cfg), encoding="utf-8")

    def test_reads_the_node_config(self):
        self.write(41030, node_config(ROUTES))
        self.assertEqual(cr.node_split_targets(41030), cr.split_targets(ROUTES))
        self.write(41031, node_config(["0.0.0.0/0"]))
        self.assertEqual(cr.node_split_targets(41031), [])
        self.assertEqual(cr.node_split_targets(41032), [])       # no config
        (self.tmp / "xray-config-41033.json").write_text("{bad", encoding="utf-8")
        self.assertEqual(cr.node_split_targets(41033), [])


class ExitNodeNoteTest(unittest.TestCase):
    def setUp(self):
        saved = dict(cr._exit_nodes)
        self.addCleanup(lambda: (cr._exit_nodes.clear(), cr._exit_nodes.update(saved)))

    def test_exit_node_chain(self):
        c = {"id": "chain-24", "port": 31910, "hops": [{"kind": "proxy", "ref": "Proxy-121"},
                                                       {"kind": "proxy", "ref": "Proxy-7"}]}
        cr.build_chain_config(c, 1191, [], [41001, 41002], exit_port=41030, bridge_port=2009,
                              bridge_dests={1: [SERVER]})
        self.assertEqual(cr.exit_node_port(31910), 41030)
        self.assertEqual(cr.exit_node_port(41002), 41030)        # probe-N: the same way
        self.assertEqual(cr.exit_node_port(41001), 0)            # probe-1: the bridge only

    def test_socket_last_hop_and_rebuild_forgets(self):
        c = {"id": "chain-25", "port": 31905, "hops": [{"kind": "proxy", "ref": "Proxy-206"},
                                                       {"kind": "proxy", "ref": "Proxy-7", "socket": True}]}
        cr.build_chain_config(c, 1276, [], [41011, 41012], socket_ports={1: 41030})
        self.assertEqual(cr.exit_node_port(31905), 41030)
        self.assertEqual(cr.exit_node_port(41012), 41030)
        cr.build_chain_config(c, 1276, [VLESS], [41011, 41012])  # the last hop dialled by URL now
        self.assertEqual(cr.exit_node_port(31905), 0)
        self.assertEqual(cr.exit_node_port(41012), 0)


class SplitProbeTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(cr._split_good.clear)

    def test_probe_asks_the_node_subnets_not_the_internet(self):
        srv = SplitSocks5(answer={("172.16.5.9", 22)})
        self.addCleanup(srv.close)
        targets = cr.split_targets(ROUTES)
        with mock.patch.object(cr, "_split_probe_of", return_value=(41030, targets)):
            ok, ms = cr.probe(srv.port, timeout=3)
        self.assertTrue(ok)
        self.assertGreaterEqual(ms, 1)
        hosts = {h for h, _p in srv.targets}
        self.assertTrue(hosts <= set(targets), hosts)
        self.assertFalse(any(h for h, *_r in cr.PROBE_TARGETS if h in hosts))
        self.assertEqual(cr._split_good[41030], ("172.16.5.9", 22))
        # next time the address that answered is asked first and alone
        srv.targets.clear()
        with mock.patch.object(cr, "_split_probe_of", return_value=(41030, targets)):
            self.assertTrue(cr.probe(srv.port, timeout=3)[0])
        self.assertEqual(srv.targets, [("172.16.5.9", 22)])

    def test_nothing_answers_is_down_within_the_timeout(self):
        srv = SplitSocks5()
        self.addCleanup(srv.close)
        started = time.monotonic()
        self.assertEqual(cr.probe_split(srv.port, ["10.1.1.1", "10.1.1.2"], timeout=1.0), (False, None))
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertEqual(cr.probe_split(cr.free_port(), ["10.1.1.1"], timeout=1.0), (False, None))
        self.assertEqual(cr.probe_split(srv.port, [], timeout=1.0), (False, None))

    def test_ordinary_chain_keeps_the_internet_probe(self):
        self.assertIsNone(cr._split_probe_of(cr.free_port()))


if __name__ == "__main__":
    unittest.main()
