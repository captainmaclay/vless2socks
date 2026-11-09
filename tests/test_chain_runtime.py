"""vless2socks/chain_runtime (MODS_CONTRACT.md "Mod chains", Runtime): the xray config of a chain (tags, dialerProxy,
inbounds, refused protos), signature, the chain process with a fake Popen, orphans, probe through a fake SOCKS5."""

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

UUID = "11111111-2222-3333-4444-555555555555"
VLESS = (f"vless://{UUID}@ger2.example:443?type=ws&path=%2Fws&security=tls&sni=ger2.example#v")
PRIV = "aGVsbG9oZWxsb2hlbGxvaGVsbG9oZWxsb2hlbGxvMTI="
PUB = "c2VydmVyc2VydmVyc2VydmVyc2VydmVyc2VydmVyMTI="
WG = f"wireguard://{PRIV}:{PUB}@203.0.113.7:51820?address=10.0.0.2/32#wg"
AWG = f"amneziawg://{PRIV}:{PUB}@203.0.113.8:4444?address=10.8.1.2/32&jc=4&jmin=10&jmax=50#awg"
SOCKS = "socks5://user:secret@198.51.100.4:1080#s"
OVPN = "openvpn://203.0.113.9:1194?proto=udp#o"


def chain(n, port=1903):
    return {"id": "chain-3", "port": port, "hops": [{"kind": "group", "ref": "discord1.vless"}] +
            [{"kind": "proxy", "ref": f"Proxy-{k}"} for k in range(2, n + 1)]}


def low_free_port():
    """A free port p with p + 10000 free too (a chain port: its HTTP inbound is port + 10000)."""
    for p in range(31000, 41000):
        try:
            for q in (p, p + cr.HTTP_OFFSET):
                with socket.socket() as s:
                    s.bind(("127.0.0.1", q))
            return p
        except OSError:
            continue
    raise RuntimeError("no free port")


class ConfigTest(unittest.TestCase):
    def test_four_hops(self):
        x = cr.build_chain_config(chain(4), 1262, [VLESS, WG, SOCKS], [21001, 21002, 21003, 21004])
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(list(outs), ["hop1", "hop2", "hop3", "hop4"])
        self.assertEqual(outs["hop1"]["protocol"], "socks")
        self.assertEqual(outs["hop1"]["settings"]["servers"], [{"address": "127.0.0.1", "port": 1262}])
        self.assertNotIn("streamSettings", outs["hop1"])
        self.assertEqual([outs[f"hop{k}"]["protocol"] for k in (2, 3, 4)], ["vless", "wireguard", "socks"])
        for k in (2, 3, 4):
            self.assertEqual(outs[f"hop{k}"]["streamSettings"]["sockopt"]["dialerProxy"], f"hop{k - 1}")
            self.assertNotIn("sendThrough", outs[f"hop{k}"])
        vless = outs["hop2"]["streamSettings"]                    # the vless stream is kept, sockopt added
        self.assertEqual((vless["network"], vless["security"], vless["wsSettings"]["path"]), ("ws", "tls", "/ws"))
        self.assertEqual(outs["hop2"]["settings"]["id"], UUID)
        self.assertEqual(outs["hop3"]["settings"]["peers"][0]["endpoint"], "203.0.113.7:51820")

        ins = {i["tag"]: i for i in x["inbounds"]}
        self.assertEqual(list(ins), ["chain-in", "chain-http", "probe-1", "probe-2", "probe-3", "probe-4"])
        self.assertEqual((ins["chain-in"]["protocol"], ins["chain-in"]["port"], ins["chain-in"]["listen"]),
                         ("socks", 1903, "127.0.0.1"))
        self.assertTrue(ins["chain-in"]["settings"]["udp"])
        self.assertEqual((ins["chain-http"]["protocol"], ins["chain-http"]["port"]), ("http", 11903))
        self.assertEqual([ins[f"probe-{k}"]["port"] for k in (1, 2, 3, 4)], [21001, 21002, 21003, 21004])
        self.assertTrue(all(i["listen"] == "127.0.0.1" for i in x["inbounds"]))

        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual(rules, {("chain-in", "chain-http"): "hop4", ("probe-1",): "hop1", ("probe-2",): "hop2",
                                 ("probe-3",): "hop3", ("probe-4",): "hop4"})
        self.assertEqual(x["log"], {"loglevel": "warning", "access": "none"})
        json.dumps(x)

    def test_one_hop_is_the_node_itself(self):
        x = cr.build_chain_config(chain(1), 1262, [], [21001])
        self.assertEqual([o["tag"] for o in x["outbounds"]], ["hop1"])
        self.assertEqual(x["routing"]["rules"][0]["outboundTag"], "hop1")

    def test_refused(self):
        for url, word in ((AWG, "AmneziaWG"), (OVPN, "OpenVPN")):
            with self.assertRaises(cr.ChainError) as e:
                cr.build_chain_config(chain(2), 1262, [url], [1, 2])
            self.assertIn(word, str(e.exception))
            self.assertIn("звено 2", str(e.exception))
        with self.assertRaises(cr.ChainError) as e:
            cr.build_chain_config(chain(2), 1262, ["vless://broken"], [1, 2])
        self.assertNotIn("vless://", str(e.exception))
        bad = [(chain(2), 1262, [VLESS], [1]), (chain(2), 1262, [], [1, 2]), ({"hops": [], "port": 1903}, 1262, [], []),
               (chain(1, port=0), 1262, [], [1]), (chain(1), 0, [], [1])]
        for args in bad:
            with self.assertRaises(cr.ChainError):
                cr.build_chain_config(*args)

    def test_signature(self):
        s = cr.signature(chain(2), 1262, [WG])
        self.assertEqual(s, cr.signature(chain(2), 1262, [WG]))
        self.assertNotEqual(s, cr.signature(chain(2), 1263, [WG]))
        self.assertNotEqual(s, cr.signature(chain(2, port=1904), 1262, [WG]))
        self.assertNotEqual(s, cr.signature(chain(2), 1262, [WG + "x"]))
        self.assertNotIn(PRIV, s)
        e = cr.signature(chain(2), 1262, [], exit_port=1310, bridge_port=2000)        # exit-node mode
        self.assertNotEqual(s, e)
        self.assertEqual(e, cr.signature(chain(2), 1262, [], exit_port=1310, bridge_port=2000))
        self.assertNotEqual(e, cr.signature(chain(2), 1262, [], exit_port=1311, bridge_port=2000))
        self.assertNotEqual(e, cr.signature(chain(2), 1262, [], exit_port=1310, bridge_port=2001))
        self.assertEqual(s, cr.signature(chain(2), 1262, [WG], bridge_port=2000))      # no exit port: not the mode

    def test_exit_node_mode(self):
        """A busy WireGuard exit: hop N = socks to the node's own port (no dialerProxy), bridge-in -> hop N-1."""
        x = cr.build_chain_config(chain(3), 1262, [VLESS], [21001, 21002, 21003], exit_port=1310, bridge_port=2000)
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(list(outs), ["hop1", "hop2", "hop3"])
        self.assertEqual(outs["hop2"]["protocol"], "vless")
        self.assertEqual(outs["hop2"]["streamSettings"]["sockopt"]["dialerProxy"], "hop1")
        self.assertEqual(outs["hop3"], {"tag": "hop3", "protocol": "socks",
                                        "settings": {"servers": [{"address": "127.0.0.1", "port": 1310}]}})
        ins = {i["tag"]: i for i in x["inbounds"]}
        bridge = ins["bridge-in"]
        self.assertEqual((bridge["listen"], bridge["port"], bridge["protocol"], bridge["settings"]["udp"]),
                         ("127.0.0.1", 2000, "socks", True))
        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual(rules[("bridge-in",)], "hop2")
        self.assertEqual(rules[("chain-in", "chain-http")], "hop3")
        self.assertEqual(rules[("probe-3",)], "hop3")                                   # probe-N through the node
        self.assertNotIn("wireguard", json.dumps(x))
        two = cr.build_chain_config(chain(2), 1262, [], [21001, 21002], exit_port=1310, bridge_port=2000)
        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in two["routing"]["rules"]}
        self.assertEqual(rules[("bridge-in",)], "hop1")                                 # 2 hops: the node via bridge1
        for args, kw in (((chain(2), 1262, [WG], [1, 2]), {"exit_port": 1310, "bridge_port": 2000}),   # URL of hop N
                         ((chain(2), 1262, [], [1, 2]), {"exit_port": 1310, "bridge_port": 0}),
                         ((chain(1), 1262, [], [1]), {"exit_port": 1310, "bridge_port": 2000})):
            with self.assertRaises(cr.ChainError):
                cr.build_chain_config(*args, **kw)

    def test_node_hop_in_the_middle(self):
        """Variant 2: the node is hop 2 of 3 - hop2 = its socket, bridge-in -> hop1, hop3 dialled through the node."""
        x = cr.build_chain_config(chain(3), 1262, [SOCKS], [21001, 21002, 21003], exit_port=1312, bridge_port=2000,
                                  node_hop=1)
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(list(outs), ["hop1", "hop2", "hop3"])
        self.assertEqual(outs["hop2"], {"tag": "hop2", "protocol": "socks",
                                        "settings": {"servers": [{"address": "127.0.0.1", "port": 1312}]}})
        self.assertEqual(outs["hop3"]["protocol"], "socks")
        self.assertEqual(outs["hop3"]["streamSettings"]["sockopt"]["dialerProxy"], "hop2")   # through the node
        self.assertEqual(outs["hop3"]["settings"]["servers"][0]["address"], "198.51.100.4")
        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual(rules[("bridge-in",)], "hop1")
        self.assertEqual(rules[("chain-in", "chain-http")], "hop3")
        self.assertEqual(rules[("probe-2",)], "hop2")
        self.assertEqual(x, cr.build_chain_config(chain(3), 1262, [SOCKS], [21001, 21002, 21003], exit_port=1312,
                                                  bridge_port=2000, node_hop=1))
        last = cr.build_chain_config(chain(3), 1262, [VLESS], [1, 2, 3], exit_port=1312, bridge_port=2000, node_hop=2)
        self.assertEqual({tuple(r["inboundTag"]): r["outboundTag"] for r in last["routing"]["rules"]}[("bridge-in",)],
                         "hop2")                                                     # node_hop N-1 = the exit
        for bad in (3, -1):                                                          # not a hop 2..N
            with self.assertRaises(cr.ChainError):
                cr.build_chain_config(chain(3), 1262, [SOCKS], [1, 2, 3], exit_port=1312, bridge_port=2000,
                                      node_hop=bad)
        with self.assertRaises(cr.ChainError):                                       # URLs: N-2 with a node hop
            cr.build_chain_config(chain(3), 1262, [SOCKS, VLESS], [1, 2, 3], exit_port=1312, bridge_port=2000,
                                  node_hop=1)
        s1 = cr.signature(chain(3), 1262, [SOCKS], exit_port=1312, bridge_port=2000, node_hop=1)
        self.assertNotEqual(s1, cr.signature(chain(3), 1262, [SOCKS], exit_port=1312, bridge_port=2000, node_hop=2))

    def test_auto_pick_candidates(self):
        """Pool candidates of hop 2 get their own outbounds (through hop 1) and probe inbounds."""
        x = cr.build_chain_config(chain(3), 1262, [VLESS, SOCKS], [21001, 21002, 21003],
                                  candidates={1: [(SOCKS, 21011), (VLESS, 21012)]})
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(list(outs), ["hop1", "hop2", "hop3", "hop2c1", "hop2c2"])
        self.assertEqual(outs["hop2c1"]["streamSettings"]["sockopt"]["dialerProxy"], "hop1")
        self.assertEqual(outs["hop2c2"]["protocol"], "vless")
        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual(rules[("cand-2-1",)], "hop2c1")
        self.assertEqual(rules[("cand-2-2",)], "hop2c2")
        self.assertEqual(rules[("chain-in", "chain-http")], "hop3")                 # the chain itself unchanged
        ins = {i["tag"]: i for i in x["inbounds"]}
        self.assertEqual((ins["cand-2-1"]["port"], ins["cand-2-1"]["settings"]["udp"]), (21011, False))
        with self.assertRaises(cr.ChainError):
            cr.build_chain_config(chain(3), 1262, [VLESS, SOCKS], [1, 2, 3], candidates={0: [(SOCKS, 5)]})
        s0 = cr.signature(chain(3), 1262, [VLESS, SOCKS])
        self.assertNotEqual(s0, cr.signature(chain(3), 1262, [VLESS, SOCKS], candidate_urls=[SOCKS]))
        self.assertEqual(s0, cr.signature(chain(3), 1262, [VLESS, SOCKS], candidate_urls=[]))

    def test_socket_hop(self):
        """Socket hop (09.11.2026): hop 2 = socks to the running node's own port, no dialerProxy; hop 3 is dialled
        through it; `urls` - only the dialled hops."""
        x = cr.build_chain_config(chain(3), 1262, [SOCKS], [21001, 21002, 21003], socket_ports={1: 1340})
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(list(outs), ["hop1", "hop2", "hop3"])
        self.assertEqual(outs["hop2"], {"tag": "hop2", "protocol": "socks",
                                        "settings": {"servers": [{"address": "127.0.0.1", "port": 1340}]}})
        self.assertEqual(outs["hop3"]["streamSettings"]["sockopt"]["dialerProxy"], "hop2")   # through the node
        self.assertEqual(outs["hop3"]["settings"]["servers"][0]["address"], "198.51.100.4")
        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual(rules[("chain-in", "chain-http")], "hop3")
        self.assertEqual(rules[("probe-2",)], "hop2")
        self.assertNotIn("bridge-in", {i["tag"] for i in x["inbounds"]})               # nothing rides the chain
        exit_ = cr.build_chain_config(chain(2), 1262, [], [21001, 21002], socket_ports={1: 1340})
        self.assertEqual({o["tag"]: o for o in exit_["outbounds"]}["hop2"]["settings"]["servers"][0]["port"], 1340)
        both = cr.build_chain_config(chain(4), 1262, [VLESS], [1, 2, 3, 4], socket_ports={1: 1340, 3: 1341})
        outs = {o["tag"]: o for o in both["outbounds"]}
        self.assertNotIn("streamSettings", outs["hop2"])
        self.assertEqual(outs["hop3"]["protocol"], "vless")                             # the one URL: hop 3
        self.assertEqual(outs["hop3"]["streamSettings"]["sockopt"]["dialerProxy"], "hop2")
        self.assertEqual(outs["hop4"]["settings"]["servers"], [{"address": "127.0.0.1", "port": 1341}])
        self.assertNotIn("streamSettings", outs["hop4"])
        node = cr.build_chain_config(chain(4), 1262, [VLESS], [1, 2, 3, 4], exit_port=1312, bridge_port=2000,
                                     node_hop=1, socket_ports={3: 1341})              # with a node hop: N-2-1 URLs
        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in node["routing"]["rules"]}
        self.assertEqual(rules[("bridge-in",)], "hop1")
        self.assertEqual({o["tag"]: o for o in node["outbounds"]}["hop3"]["streamSettings"]["sockopt"]
                         ["dialerProxy"], "hop2")                                     # through the node hop
        self.assertEqual({o["tag"]: o for o in node["outbounds"]}["hop4"]["settings"]["servers"][0]["port"], 1341)
        bad = (((chain(3), 1262, [SOCKS, VLESS], [1, 2, 3]), {"socket_ports": {1: 1340}}),     # one URL too many
               ((chain(3), 1262, [], [1, 2, 3]), {"socket_ports": {1: 1340}}),                # one too few
               ((chain(3), 1262, [SOCKS, VLESS], [1, 2, 3]), {"socket_ports": {0: 1340}}),    # hop 1: never
               ((chain(3), 1262, [SOCKS], [1, 2, 3]), {"socket_ports": {3: 1340}}),           # no such hop
               ((chain(3), 1262, [SOCKS], [1, 2, 3]), {"socket_ports": {1: 0}}),              # no port
               ((chain(3), 1262, [], [1, 2, 3]), {"socket_ports": {1: 1340}, "exit_port": 1312,
                                                  "bridge_port": 2000, "node_hop": 1}))      # the node hop itself
        for args, kw in bad:
            with self.assertRaises(cr.ChainError):
                cr.build_chain_config(*args, **kw)

    def test_socket_candidates(self):
        """Auto-pick candidates "socket:<port>" (a running node through its socket) next to URL ones."""
        self.assertEqual(cr.socket_url(1340), "socket:1340")
        x = cr.build_chain_config(chain(3), 1262, [SOCKS], [21001, 21002, 21003], socket_ports={1: 1340},
                                  candidates={1: [(cr.socket_url(1341), 21011), (VLESS, 21012)],
                                              2: [(cr.socket_url(1342), 21013)]})
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(list(outs), ["hop1", "hop2", "hop3", "hop2c1", "hop2c2", "hop3c1"])
        self.assertEqual(outs["hop2c1"], {"tag": "hop2c1", "protocol": "socks",
                                          "settings": {"servers": [{"address": "127.0.0.1", "port": 1341}]}})
        self.assertEqual(outs["hop2c2"]["streamSettings"]["sockopt"]["dialerProxy"], "hop1")   # a URL: as before
        self.assertNotIn("streamSettings", outs["hop3c1"])
        rules = {tuple(r["inboundTag"]): r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual((rules[("cand-2-1",)], rules[("cand-2-2",)], rules[("cand-3-1",)]),
                         ("hop2c1", "hop2c2", "hop3c1"))
        ins = {i["tag"]: i for i in x["inbounds"]}
        self.assertEqual((ins["cand-2-1"]["port"], ins["cand-3-1"]["port"]), (21011, 21013))
        for wrong in ("socket:0", "socket:abc", "socket:70000"):
            with self.assertRaises(cr.ChainError):
                cr.build_chain_config(chain(2), 1262, [SOCKS], [1, 2], candidates={1: [(wrong, 5)]})

    def test_socket_signature(self):
        """A change of the socket hops or their ports (or of a socket candidate) restarts the chain; no socket
        hops - the signature of before."""
        s0 = cr.signature(chain(3), 1262, [SOCKS])
        self.assertEqual(s0, cr.signature(chain(3), 1262, [SOCKS], socket_ports={}))
        s1 = cr.signature(chain(3), 1262, [SOCKS], socket_ports={1: 1340})
        self.assertNotEqual(s0, s1)
        self.assertEqual(s1, cr.signature(chain(3), 1262, [SOCKS], socket_ports={1: 1340}))
        self.assertNotEqual(s1, cr.signature(chain(3), 1262, [SOCKS], socket_ports={1: 1341}))
        self.assertNotEqual(s1, cr.signature(chain(3), 1262, [SOCKS], socket_ports={2: 1340}))
        c1 = cr.signature(chain(3), 1262, [SOCKS], candidate_urls=[cr.socket_url(1341)], socket_ports={1: 1340})
        self.assertNotEqual(s1, c1)
        self.assertNotEqual(c1, cr.signature(chain(3), 1262, [SOCKS], candidate_urls=[cr.socket_url(1342)],
                                             socket_ports={1: 1340}))

    def test_free_port(self):
        p = cr.free_port()
        with socket.socket() as s:
            s.bind(("127.0.0.1", p))


class FakeProc:
    def __init__(self, pid=4242, exit_code=None):
        self.pid = pid
        self.code = exit_code
        self.terminated = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = 1

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.code = -9


class ProcessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_chain_rt_"))
        self.xray = self.tmp / "bin" / "xray.exe"

    def _listener(self):
        s = socket.socket()
        s.bind(("127.0.0.1", low_free_port()))
        s.listen(5)
        self.addCleanup(s.close)
        return s.getsockname()[1]

    def test_start_writes_config_and_pid_then_stop_removes_them(self):
        port = self._listener()
        x = cr.build_chain_config(chain(1, port=port), 1262, [], [cr.free_port()])
        proc = FakeProc()
        popen = mock.Mock(return_value=proc)
        cp = cr.ChainProcess("chain-3", self.tmp, xray=self.xray, popen=popen)
        cp.start(x)
        argv = popen.call_args.args[0]
        cfg_path = self.tmp / "chain-3" / "config.json"
        self.assertEqual(argv, [str(self.xray), "run", "-c", str(cfg_path)])
        kw = popen.call_args.kwargs
        self.assertEqual(kw["cwd"], str(self.xray.parent))
        if hasattr(cr.subprocess, "CREATE_NO_WINDOW"):
            self.assertTrue(kw["creationflags"] & cr.subprocess.CREATE_NO_WINDOW)
        self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8")), x)
        self.assertEqual((self.tmp / "chain-3" / "pid").read_text(encoding="utf-8"), "4242")
        self.assertTrue(cp.running())
        self.assertEqual(cp.pid, 4242)
        cp.stop()
        self.assertTrue(proc.terminated)
        self.assertFalse(cp.running())
        self.assertIsNone(cp.pid)
        self.assertFalse(cfg_path.exists())
        self.assertFalse((self.tmp / "chain-3" / "pid").exists())

    def test_xray_exits_at_once_masked_tail(self):
        def popen(argv, stdout=None, **kw):
            stdout.write(f"Failed to start: bad key {PRIV} for vless://{UUID}@h:1\n".encode())
            return FakeProc(exit_code=23)

        x = cr.build_chain_config(chain(1, port=low_free_port()), 1262, [], [cr.free_port()])
        cp = cr.ChainProcess("chain-3", self.tmp, xray=self.xray, popen=popen)
        with self.assertRaises(cr.ChainError) as e:
            cp.start(x)
        text = str(e.exception)
        self.assertIn("завершился", text)
        self.assertIn("Failed to start", text)
        self.assertNotIn(PRIV, text)
        self.assertNotIn(UUID, text)
        self.assertFalse((self.tmp / "chain-3" / "config.json").exists())

    def test_port_never_opens(self):
        proc = FakeProc()
        x = cr.build_chain_config(chain(1, port=low_free_port()), 1262, [], [cr.free_port()])
        cp = cr.ChainProcess("chain-3", self.tmp, xray=self.xray, popen=mock.Mock(return_value=proc))
        with mock.patch.object(cr, "START_TIMEOUT_S", 0.3), self.assertRaises(cr.ChainError) as e:
            cp.start(x)
        self.assertIn("не открылся", str(e.exception))
        self.assertTrue(proc.terminated)
        self.assertFalse(cp.running())

    def test_no_xray(self):
        from vless2socks.xray import binary
        cp = cr.ChainProcess("chain-3", self.tmp, popen=mock.Mock())
        with mock.patch.object(binary, "find_xray", side_effect=binary.XrayNotFound("x")), \
             self.assertRaises(cr.ChainError):
            cp.start(cr.build_chain_config(chain(1), 1262, [], [1]))

    def test_kill_orphans(self):
        now = time.time()
        for cid, pid in (("chain-1", 101), ("chain-2", 102), ("chain-3", 103), ("chain-4", 104)):
            d = self.tmp / cid
            d.mkdir()
            (d / "pid").write_text(str(pid), encoding="utf-8")
            (d / "config.json").write_text("{}", encoding="utf-8")
        (self.tmp / "chain-5").mkdir()                                 # no pid file: left alone
        (self.tmp / "chain-5" / "config.json").write_text("{}", encoding="utf-8")
        info = {101: ("xray.exe", now - 60),          # ours: killed
                102: ("chrome.exe", now - 60),        # pid reused by another program
                103: ("xray.exe", now + 3600),        # pid reused by a node's xray started later
                104: None}                            # gone
        with mock.patch.object(cr, "_proc_info", side_effect=lambda pid: info[pid]), \
             mock.patch.object(cr, "_kill", return_value=True) as kill:
            self.assertEqual(cr.kill_orphans(self.tmp), 1)
        kill.assert_called_once_with(101)
        for cid in ("chain-1", "chain-2", "chain-3", "chain-4"):
            self.assertFalse((self.tmp / cid / "pid").exists())
            self.assertFalse((self.tmp / cid / "config.json").exists())
        self.assertTrue((self.tmp / "chain-5" / "config.json").exists())
        self.assertEqual(cr.kill_orphans(self.tmp / "missing"), 0)

    def test_proc_info_of_this_process(self):
        import os
        import sys
        info = cr._proc_info(os.getpid())
        self.assertIsNotNone(info)
        self.assertTrue(info[0].startswith("python"))
        self.assertLess(info[1], time.time() + 1)
        if sys.platform == "win32":
            self.assertIsNone(cr._proc_info(0x7FFFFFF0))


class FakeSocks5:
    """A local SOCKS5 server answering every CONNECT with a fixed HTTP status line."""

    def __init__(self, status="204 No Content"):
        self.status = status
        self.targets = []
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
            with conn:
                try:
                    conn.recv(3)                                 # greeting
                    conn.sendall(b"\x05\x00")
                    head = conn.recv(4)
                    n = conn.recv(1)[0]
                    host = conn.recv(n).decode()
                    port = struct.unpack("!H", conn.recv(2))[0]
                    self.targets.append((head[1], host, port))
                    conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                    conn.recv(4096)                              # the GET
                    conn.sendall(f"HTTP/1.1 {self.status}\r\nContent-Length: 0\r\n\r\n".encode())
                except OSError:
                    pass

    def close(self):
        self.sock.close()


class ProbeTest(unittest.TestCase):
    def test_204_is_ok_with_ping(self):
        srv = FakeSocks5()
        self.addCleanup(srv.close)
        ok, ms = cr.probe(srv.port, timeout=3)
        self.assertTrue(ok)
        self.assertIsInstance(ms, int)
        self.assertGreaterEqual(ms, 1)
        self.assertEqual(srv.targets, [(1, "www.gstatic.com", 80)])

    def test_other_status_or_nothing_is_not_ok(self):
        srv = FakeSocks5("200 OK")
        self.addCleanup(srv.close)
        self.assertEqual(cr.probe(srv.port, timeout=3), (False, None))
        self.assertEqual(cr.probe(cr.free_port(), timeout=1), (False, None))

    def test_exit_ip(self):
        import geo_ip
        geo = {"ip": "185.184.195.70", "country": "Netherlands", "flag": "🇳🇱", "verified": True}
        with mock.patch.object(geo_ip, "fetch_geo_via_socks", return_value=geo) as f:
            self.assertEqual(cr.exit_ip(1903), {"ip": "185.184.195.70", "country": "Netherlands", "flag": "🇳🇱"})
        f.assert_called_once_with("127.0.0.1", 1903, timeout=10.0)
        with mock.patch.object(geo_ip, "fetch_geo_via_socks", return_value={"ip": "", "verified": False}):
            self.assertEqual(cr.exit_ip(1903), {})
        with mock.patch.object(geo_ip, "fetch_geo_via_socks", side_effect=OSError):
            self.assertEqual(cr.exit_ip(1903), {})


class WireGuardOnBridgeTest(unittest.TestCase):
    """config_builder (fix 08.11.2026): a WireGuard node with On-Bridge dials through bridge-hop; AmneziaWG does not
    (it dials from its own mihomo)."""

    def _config(self, url, **extra):
        from vless2socks.config import load_config
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"url": url, "listen": "127.0.0.1:1310", **extra}, f)
        try:
            return load_config(f.name)
        finally:
            Path(f.name).unlink()

    def test_wireguard_with_bridge(self):
        from vless2socks import bridge
        from vless2socks.xray import config_builder
        x = config_builder.build_xray_config(self._config(WG, bridgeVia="127.0.0.1:1262"))
        wg = x["outbounds"][0]
        self.assertEqual(wg["protocol"], "wireguard")
        self.assertEqual(wg["streamSettings"]["sockopt"]["dialerProxy"], bridge.OUTBOUND_TAG)
        self.assertNotIn("sendThrough", wg)
        hop = next(o for o in x["outbounds"] if o["tag"] == bridge.OUTBOUND_TAG)
        self.assertEqual(hop["settings"]["servers"][0], {"address": "127.0.0.1", "port": 1262})
        plain = config_builder.build_xray_config(self._config(WG, sendThrough="none"))
        self.assertFalse(any(o.get("tag") == bridge.OUTBOUND_TAG for o in plain["outbounds"]))
        self.assertNotIn("streamSettings", plain["outbounds"][0])

    def test_amneziawg_never_through_the_bridge(self):
        from vless2socks import bridge
        from vless2socks.url import AmneziaWGServer
        from vless2socks.xray import config_builder
        cfg = self._config(AWG, bridgeVia="127.0.0.1:1262")
        self.assertIsInstance(cfg.server, AmneziaWGServer)
        cfg.server.local_socks_port = 40001
        x = config_builder.build_xray_config(cfg)
        self.assertFalse(any(o.get("tag") == bridge.OUTBOUND_TAG for o in x["outbounds"]))
        self.assertNotIn("dialerProxy", x["outbounds"][0].get("streamSettings", {}).get("sockopt", {}))



class ReservedHopConfigTest(unittest.TestCase):
    """Reserved hops (decision of the user 09.11.2026): WireGuard by its URL, AmneziaWG as a private mihomo
    ("socket:<port>"), bridge-in of the chain -> the hop before the reserved one."""

    def test_bridge_in_and_private_amnezia_candidates(self):
        c = chain(3)
        c["hops"][2]["reserve"] = True
        x = cr.build_chain_config(c, 1262, [VLESS, WG], [21001, 21002, 21003],
                                  candidates={2: [(WG, 21101), (cr.socket_url(25001), 21102)]},
                                  reserve_bridges={2: 2000})
        ins = {i["tag"]: i for i in x["inbounds"]}
        rules = {r["inboundTag"][0]: r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual((ins["bridge-in"]["port"], ins["bridge-in"]["settings"]["udp"]), (2000, True))
        self.assertEqual(rules["bridge-in"], "hop2")                    # the mihomo reaches its server via hop 2
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(outs["hop3c2"]["settings"]["servers"], [{"address": "127.0.0.1", "port": 25001}])
        self.assertNotIn("streamSettings", outs["hop3c2"])
        self.assertEqual(outs["hop3c1"]["streamSettings"]["sockopt"]["dialerProxy"], "hop2")
        self.assertEqual(rules["cand-3-2"], "hop3c2")

    def test_current_amnezia_is_a_socket_hop_with_its_bridge(self):
        c = chain(2)
        c["hops"][1]["reserve"] = True
        x = cr.build_chain_config(c, 1262, [], [21001, 21002], socket_ports={1: 25000}, reserve_bridges={1: 2001})
        outs = {o["tag"]: o for o in x["outbounds"]}
        self.assertEqual(outs["hop2"]["settings"]["servers"], [{"address": "127.0.0.1", "port": 25000}])
        rules = {r["inboundTag"][0]: r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual(rules["bridge-in"], "hop1")

    def test_with_a_node_hop_the_reserved_bridge_has_its_own_tag(self):
        c = chain(3)
        x = cr.build_chain_config(c, 1262, [], [1, 2, 3], exit_port=1340, bridge_port=2000, node_hop=1,
                                  socket_ports={2: 25000}, reserve_bridges={2: 2005})
        rules = {r["inboundTag"][0]: r["outboundTag"] for r in x["routing"]["rules"]}
        self.assertEqual((rules["bridge-in"], rules["bridge-in-3"]), ("hop1", "hop2"))
        with self.assertRaises(cr.ChainError):
            cr.build_chain_config(c, 1262, [], [1, 2, 3], exit_port=1340, bridge_port=2000, node_hop=1,
                                  socket_ports={2: 25000}, reserve_bridges={2: 2000})   # the node's bridge port
        with self.assertRaises(cr.ChainError):
            cr.build_chain_config(chain(2), 1262, [WG], [1, 2], reserve_bridges={0: 2000})

    def test_signature_private_copies(self):
        c = chain(2)
        a = cr.signature(c, 1262, [], private=["1:" + AWG])
        self.assertEqual(a, cr.signature(c, 1262, [], private=["1:" + AWG]))
        self.assertNotEqual(a, cr.signature(c, 1262, [], private=["1:" + AWG + "x"]))
        self.assertEqual(cr.signature(c, 1262, [WG]), cr.signature(c, 1262, [WG], private=None))   # old hashes

    def test_kill_orphans_kills_private_mihomo(self):
        tmp = Path(tempfile.mkdtemp(prefix="v2s_chain_awg_"))
        now = time.time()
        d = tmp / "chain-1" / "awg-2-0"
        d.mkdir(parents=True)
        (d / "pid").write_text("201", encoding="utf-8")
        (d / "config.yaml").write_text("{}", encoding="utf-8")
        e = tmp / "chain-1" / "awg-2-1"
        e.mkdir()
        (e / "pid").write_text("202", encoding="utf-8")
        info = {201: ("mihomo.exe", now - 60), 202: ("chrome.exe", now - 60)}
        with mock.patch.object(cr, "_proc_info", side_effect=lambda pid: info.get(pid)), \
             mock.patch.object(cr, "_kill", return_value=True) as kill:
            self.assertEqual(cr.kill_orphans(tmp), 1)
        kill.assert_called_once_with(201)
        self.assertFalse(d.exists() or e.exists())                      # the configs with keys are gone


class PrivateAWGTest(unittest.TestCase):
    """vless2socks.chain_awg.PrivateAWG with a fake Popen: no mihomo is started."""

    def setUp(self):
        from vless2socks import chain_awg
        self.ca = chain_awg
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_chain_awg_"))
        self.calls = []

    def popen(self, args, **kw):
        self.calls.append(args)
        self.proc = FakeProc(pid=777)
        return self.proc

    def test_start_writes_config_via_the_bridge_and_removes_the_key(self):
        opened = []
        p = self.ca.PrivateAWG(self.tmp / "chain-1", "2-1", exe=Path("mihomo.exe"), popen=self.popen,
                               port_open=lambda port: opened.append(port) or len(opened) > 1, sleep=lambda s: None)
        port = p.launch(AWG, 2000, 25001)
        self.assertEqual(port, 25001)
        cfg = json.loads((p.dir / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["socks-port"], 25001)
        bridge = next(x for x in cfg["proxies"] if x["name"] == "bridge-hop")
        self.assertEqual((bridge["server"], bridge["port"], bridge["udp"]), ("127.0.0.1", 2000, True))
        self.assertEqual(cfg["proxies"][0]["dialer-proxy"], "bridge-hop")
        self.assertEqual((p.dir / "pid").read_text(encoding="utf-8"), "777")
        p.wait(timeout=5)
        self.assertFalse((p.dir / "config.yaml").exists())               # the key is not left on disk
        self.assertTrue(p.running())
        p.stop()
        self.assertFalse(p.dir.exists())
        self.assertTrue(self.proc.terminated)

    def test_exit_and_bad_url(self):
        p = self.ca.PrivateAWG(self.tmp / "chain-1", "2-0", exe=Path("mihomo.exe"), popen=self.popen,
                               port_open=lambda port: False, sleep=lambda s: None)
        p.launch(AWG, 2000, 25002)
        self.proc.code = 1
        with self.assertRaises(self.ca.PrivateAWGError) as err:
            p.wait(timeout=1)
        self.assertNotIn(PRIV, str(err.exception))
        self.assertFalse(p.dir.exists())
        with self.assertRaises(self.ca.PrivateAWGError):
            p.launch(WG, 2000, 25003)                                    # not AmneziaWG


if __name__ == "__main__":
    unittest.main()
